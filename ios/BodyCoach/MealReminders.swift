import Foundation
import SwiftUI
import UserNotifications

struct MealSlot {
    let hour: Int, minute: Int, fraction: Double, title: String
    var id: String { String(format: "%02d%02d", hour, minute) }
    var time: String { String(format: "%02d:%02d", hour, minute) }
    static let all = [Self(hour: 8, minute: 0, fraction: 0.20, title: "早餐"),
                      Self(hour: 11, minute: 0, fraction: 0.50, title: "午餐"),
                      Self(hour: 17, minute: 0, fraction: 0.80, title: "晚餐"),
                      Self(hour: 19, minute: 30, fraction: 1, title: "晚间加餐")]

    func reminder(targets: [String: Double], actual: [String: Double], asOf: Date) -> String? {
        var gaps: [String: Double] = [:]
        var amounts = [String]()
        for (key, name, unit) in IntakeGoals.fields {
            guard let goal = targets[key], goal > 0, let taken = actual[key] else { continue }
            let target = goal * fraction
            let lower = key == "water" ? 1.0 : (key == "energy" ? 0.95 : 0.90)
            guard taken + 0.000001 < target * lower else { continue }
            let gap = target - taken
            gaps[key] = gap
            let size = gap.formatted(.number.precision(.fractionLength(0...(unit == "g" ? 1 : 0))))
            amounts.append("\(name) \(size) \(unit)")
        }
        guard !amounts.isEmpty else { return nil }
        let energyFull = actual["energy"].flatMap { a in targets["energy"].map { a >= $0 * 0.95 } } ?? false
        var foods = [String]()
        if gaps["protein"] != nil && gaps["carb"] != nil {
            foods.append(hour == 8 || hour == 19 ? "燕麦配无糖酸奶" : "米饭配鱼或豆腐")
        } else if gaps["protein"] != nil {
            foods.append(hour == 8 || hour == 19 ? "一杯原味高蛋白酸奶" : "一掌心鱼肉或豆腐")
        } else if gaps["carb"] != nil {
            foods.append(hour == 8 || hour == 19 ? "一根香蕉" : "半碗熟米饭")
        }
        if gaps["fat"] != nil { foods.append("一小把原味坚果") }
        if foods.isEmpty && gaps["energy"] != nil { foods.append("一小碗燕麦配牛奶") }
        var suggestion = foods.isEmpty ? "" : (energyFull ? "下一餐可替换为" : "可选") + foods.joined(separator: "、") + "。"
        if let water = gaps["water"] { suggestion += "可先喝约 \(Int(min(water.rounded(.up), 250))) mL 水。" }
        return "按 \(Beijing.clock(asOf)) 的登记，到这餐的累计目标还差" + amounts.joined(separator: "、") + "。" + suggestion
    }
}

enum IntakeGoals {
    struct Target: Codable { let day: String; let value: Double }
    static let fields = [("energy", "热量", "kcal"), ("protein", "蛋白质", "g"), ("carb", "碳水", "g"),
                         ("fat", "脂肪", "g"), ("water", "饮水", "mL")]

    @MainActor static func resolve(_ log: FoodAPI.Log, day: String, keys: Credentials,
                                   lookupEarlier: Bool = true) async -> [String: Target] {
        let path = "meal-reminder-goals-" + keys.account + ".json"
        var targets = (try? Disk.load(path, as: [String: Target].self))?.filter { $0.value.day <= day } ?? [:]
        for (key, value) in log.goals { targets[key] = Target(day: day, value: value) }
        if lookupEarlier, targets.count < 4, let earlier = try? await FoodAPI.recentGoals(before: day, keys: keys) {
            for (key, previous) in earlier where (targets[key]?.day ?? "") < previous.day {
                targets[key] = Target(day: previous.day, value: previous.value)
            }
        }
        guard !Task.isCancelled, (try? Credentials.current().account) == keys.account else { return [:] }
        if Beijing.day(Date()) == day { try? Disk.save(targets, path) }
        if let protein = targets["protein"], let carb = targets["carb"], let fat = targets["fat"] {
            let sources = Set([protein.day, carb.day, fat.day]).sorted().joined(separator: "、")
            targets["energy"] = Target(day: sources, value: 4 * (protein.value + carb.value) + 9 * fat.value)
        }
        return targets
    }
}

struct MealProgressRoute: Identifiable, Equatable {
    let day: String
    var slot: String?
    var id: String { day + "/" + (slot ?? "") }
}

struct MealProgressView: View {
    let route: MealProgressRoute
    @Environment(\.dismiss) private var dismiss
    @State private var log: FoodAPI.Log?
    @State private var targets: [String: IntakeGoals.Target] = [:]
    @State private var status = ""
    @State private var loading = false

    var body: some View {
        NavigationStack {
            List {
                Section {
                    LabeledContent("日期", value: route.day)
                    if let slot = MealSlot.all.first(where: { $0.id == route.slot }) {
                        LabeledContent("\(slot.time) \(slot.title)检查", value: "全天目标的 \(Int(slot.fraction * 100))%")
                    }
                    if let log {
                        Text("训记 · \(Beijing.clock(log.readAt)) 更新").font(.footnote).foregroundStyle(.secondary)
                        if !log.hasDay { Text("这天暂无训记餐食登记。").font(.footnote).foregroundStyle(.secondary) }
                    }
                }
                if let log {
                    Section("全天摄入") {
                        ForEach(IntakeGoals.fields, id: \.0) { key, name, unit in
                            progressRow(name, unit: unit, actual: log.intake[key], target: targets[key])
                        }
                    }
                }
                if loading { ProgressView("正在读取训记") }
                if !status.isEmpty { Text(status).foregroundStyle(.secondary) }
            }
            .navigationTitle("进食进度")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("完成") { dismiss() } }
                ToolbarItem(placement: .primaryAction) {
                    Button("刷新", systemImage: "arrow.clockwise") { Task { await load() } }.disabled(loading)
                }
            }
            .task(id: route.id) { await load() }
            .refreshable { await load() }
        }
    }

    private func progressRow(_ name: String, unit: String, actual: Double?, target: IntakeGoals.Target?) -> some View {
        let format = FloatingPointFormatStyle<Double>.number.precision(.fractionLength(0...(unit == "g" ? 1 : 0)))
        let read = actual.map { $0.formatted(format) } ?? "—"
        let goal = target.map { $0.value.formatted(format) } ?? "—"
        return VStack(alignment: .leading, spacing: 5) {
            LabeledContent(name, value: "\(read) / \(goal) \(unit)").monospacedDigit()
            if let actual, let target {
                let percentage = actual / target.value
                ProgressView(value: min(1, max(0, percentage)))
                    .accessibilityLabel("\(name)进度")
                    .accessibilityValue(percentage.formatted(.percent.precision(.fractionLength(0))))
                Text(actual < target.value ? "距全天目标还差 \((target.value - actual).formatted(format)) \(unit)" : "达到全天目标")
                    .font(.caption).foregroundStyle(.secondary)
            }
            if let target, target.day != route.day {
                Text("目标来源 \(target.day)").font(.caption).foregroundStyle(.secondary)
            } else if target == nil {
                Text("目标尚未同步").font(.caption).foregroundStyle(.secondary)
            }
        }
    }

    @MainActor private func load() async {
        guard !loading else { return }
        loading = true; status = ""
        defer { loading = false }
        do {
            let keys = try Credentials.current()
            guard !keys.food.isEmpty else { throw AppIssue("在设置中导入训记饮食授权后可查看进度。") }
            let snapshot = try await FoodAPI.log(day: route.day, keys: keys)
            let goals = await IntakeGoals.resolve(snapshot, day: route.day, keys: keys)
            guard !Task.isCancelled, try Credentials.current().account == keys.account else { return }
            log = snapshot; targets = goals
        } catch {
            if !Task.isCancelled { status = error.localizedDescription }
        }
    }
}

@MainActor final class MealReminders {
    static let shared = MealReminders()
    private var fetch: Task<Void, Never>?
    private var lastRead: Date?
    private var lastAccount: String?
    private var generation = 0
    private var lastGoalLookup = ""

    func cancelRefresh() { fetch?.cancel() }

    func clear() {
        generation += 1
        lastRead = nil
        lastGoalLookup = ""
        let center = UNUserNotificationCenter.current()
        center.removePendingNotificationRequests(withIdentifiers: MealSlot.all.map { "food-slot-\($0.hour)" })
    }

    func refresh(force: Bool = false) async {
        if AppAlerts.shared.remoteMeals { return }
        guard AppAlerts.enabled(.meals), let keys = try? Credentials.current(), !keys.food.isEmpty else { clear(); return }
        let today = Beijing.day(Date())
        if lastAccount != keys.account { clear(); lastAccount = keys.account }
        if let fetch {
            await fetch.value
            if force { await refresh(force: true) }
            return
        }
        if !force, let lastRead, Beijing.day(lastRead) == today, Date().timeIntervalSince(lastRead) < 120 { return }
        let task = Task {
            do {
                let log = try await FoodAPI.log(day: today, keys: keys)
                await update(log, day: today, account: keys.account)
            } catch { /* A failed refresh keeps the last dated reminder for this day. */ }
            fetch = nil
        }
        fetch = task
        await task.value
    }

    func update(_ log: FoodAPI.Log, day: String, account: String) async {
        guard AppAlerts.enabled(.meals), !AppAlerts.shared.remoteMeals, (try? Credentials.current().account) == account,
              day == Beijing.day(Date()), day == Beijing.day(log.readAt) else { return }
        if lastAccount != account { clear(); lastAccount = account }
        guard lastRead.map({ $0 <= log.readAt }) ?? true else { return }
        lastRead = log.readAt
        generation += 1
        let version = generation
        guard let keys = try? Credentials.current(), keys.account == account else { return }
        let lookup = lastGoalLookup != account + day
        let resolved = await IntakeGoals.resolve(log, day: day, keys: keys, lookupEarlier: lookup)
        guard generation == version, !Task.isCancelled, (try? Credentials.current().account) == account else { return }
        if resolved.keys.contains("energy") && resolved.keys.contains("water") { lastGoalLookup = account + day }
        let targets = resolved.mapValues(\.value)
        let center = UNUserNotificationCenter.current()
        for slot in MealSlot.all {
            guard version == generation, !Task.isCancelled, (try? Credentials.current().account) == account else { return }
            let id = "food-slot-\(slot.hour)"
            var when = Beijing.calendar.dateComponents([.year,.month,.day], from: log.readAt)
            when.timeZone = Beijing.zone; when.hour = slot.hour; when.minute = slot.minute
            let advice = !log.hasDay && !targets.isEmpty
                ? "截至 \(Beijing.clock(log.readAt))，训记还没有今天的餐食登记。若这餐还没吃，可选燕麦配牛奶，或米饭配鱼和蔬菜。"
                : slot.reminder(targets: targets, actual: log.intake, asOf: log.readAt)
            guard let fire = Beijing.calendar.date(from: when), fire > Date(), let body = advice else {
                center.removePendingNotificationRequests(withIdentifiers: [id])
                continue
            }
            let content = UNMutableNotificationContent()
            content.title = slot.title + "前的摄入提醒"; content.body = body; content.sound = .default
            content.threadIdentifier = "food-reminders"
            content.userInfo = ["route": "meal", "account": account, "day": day, "slot": slot.id]
            try? await center.add(UNNotificationRequest(identifier: id, content: content,
                                                        trigger: UNCalendarNotificationTrigger(dateMatching: when, repeats: false)))
        }
    }
}
