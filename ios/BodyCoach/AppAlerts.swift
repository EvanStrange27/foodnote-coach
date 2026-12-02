import UIKit
import UserNotifications
import SwiftUI

struct ReportRoute: Hashable {
    let id: String
    var chat = false
}

enum FoodNoteLink: Equatable {
    case progress(MealProgressRoute)
    case report(ReportRoute)

    init?(_ url: URL, today: String = Beijing.day(Date())) {
        guard let parts = URLComponents(url: url, resolvingAgainstBaseURL: false), parts.scheme == "foodnote",
              parts.path.isEmpty, parts.user == nil, parts.password == nil, parts.port == nil, parts.fragment == nil else { return nil }
        var params: [String: String] = [:]
        for item in parts.queryItems ?? [] {
            guard params[item.name] == nil, let value = item.value else { return nil }
            params[item.name] = value
        }
        let day = params["day"]
        let validDay = day.map { $0 <= today && (try? Beijing.start($0)) != nil } ?? false
        switch parts.host {
        case "meal-progress":
            let slot = params["slot"]
            guard Set(params.keys).isSubset(of: ["day", "slot"]), day == nil || validDay,
                  slot == nil || MealSlot.all.contains(where: { $0.id == slot }) else { return nil }
            self = .progress(MealProgressRoute(day: day ?? today, slot: slot))
        case "report":
            guard params.count == 2, let kind = params["kind"], CoachReportKind(rawValue: kind) != nil,
                  let day, validDay else { return nil }
            self = .report(ReportRoute(id: kind + "/" + day))
        case "coach":
            guard params.isEmpty else { return nil }
            self = .report(ReportRoute(id: "", chat: true))
        default: return nil
        }
    }
}

@MainActor final class AppAlerts: NSObject, ObservableObject, UNUserNotificationCenterDelegate {
    enum Topic: String, CaseIterable { case reports, replies, meals
        var key: String { "alerts." + rawValue }
    }
    struct OpenTarget {
        let route: String, pair: String?, reportID: String?, account: String?
        let day: String?, slot: String?
    }
    private struct Handoff: Codable {
        let pair: String, account: String
        let coach: Bool, meals: Bool
    }
    private static let handoffKey = "foodnote-bark-handoff"
    static let shared = AppAlerts()
    @Published var target: OpenTarget?
    @Published var authorization = UNAuthorizationStatus.notDetermined
    @Published private var handoff: Handoff?
    var remoteCoach: Bool { handoff?.coach == true && handoff?.pair == (try? Connection.current()?.identity) }
    var remoteMeals: Bool {
        handoff?.meals == true && handoff?.pair == (try? Connection.current()?.identity) &&
        handoff?.account == (try? Credentials.current().account)
    }
    private var registration = "", lastRegistration = Date.distantPast
    private var registering: Task<Void, Never>?

    static func enabled(_ topic: Topic) -> Bool { UserDefaults.standard.object(forKey: topic.key) as? Bool ?? true }

    func configure() {
        UNUserNotificationCenter.current().delegate = self
        if let data = UserDefaults.standard.data(forKey: Self.handoffKey) {
            handoff = try? JSONDecoder().decode(Handoff.self, from: data)
        }
    }

    func permissions(ask: Bool) async {
        let center = UNUserNotificationCenter.current()
        let settings = await center.notificationSettings()
        let needsLocal = (!remoteCoach && (Self.enabled(.reports) || Self.enabled(.replies))) ||
                         (!remoteMeals && Self.enabled(.meals))
        if ask && needsLocal && settings.authorizationStatus == .notDetermined {
            _ = try? await center.requestAuthorization(options: [.alert, .sound])
        }
        authorization = (await center.notificationSettings()).authorizationStatus
    }

    func registerPush(force: Bool = false) async {
        guard let conn = try? Connection.current() else { return }
        if let registering {
            await registering.value
            if force { await registerPush(force: true) }
            return
        }
        let keys = try? Credentials.current()
        let account = keys.flatMap { $0.food.isEmpty ? nil : $0.account } ?? ""
        let prefs = Topic.allCases.map(Self.enabled)
        let stamp = conn.identity + account + String(describing: prefs)
        if !force && registration == stamp && Date().timeIntervalSince(lastRegistration) < 90 { return }
        let job = Task {
            defer { registering = nil }
            struct Reply: Decodable { let provider: String; let enabled: Bool, meals: Bool }
            let packet: [String: Any] = ["account": account, "reports": Self.enabled(.reports),
                                        "replies": Self.enabled(.replies), "meals": Self.enabled(.meals)]
            do {
                let data = try await conn.post("v1/notifications", body: JSONSerialization.data(withJSONObject: packet), authenticated: true)
                let ack = try JSONDecoder().decode(Reply.self, from: data)
                guard (try? Connection.current()?.identity) == conn.identity else { return }
                let previouslyRemote = remoteMeals
                let next = Handoff(pair: conn.identity, account: account,
                                   coach: ack.provider == "bark" && ack.enabled,
                                   meals: ack.provider == "bark" && ack.meals)
                handoff = next
                UserDefaults.standard.set(try? JSONEncoder().encode(next), forKey: Self.handoffKey)
                if remoteMeals && !previouslyRemote { MealReminders.shared.clear() }
                registration = stamp; lastRegistration = Date()
            } catch { registration = "" }
        }
        registering = job
        await job.value
    }

    func report(_ report: CoachReport, pair: String, revision: Bool) async {
        guard Self.enabled(.reports), !remoteCoach, (try? Connection.current()?.identity) == pair else { return }
        await present(id: "report-" + pair + "-" + report.id, title: report.kind.title + (revision ? "已更新" : "已送达"),
                      body: report.day + " " + report.kind.title + "，点开阅读全文。",
                      data: ["route": "report", "pair": pair, "report": report.id])
    }

    func coach(_ messages: [(id: String, text: String)], pair: String, cached: [String]?, reportID: String?) async {
        guard (try? Connection.current()?.identity) == pair else { return }
        let key = "notified-coach-" + pair
        let previous = UserDefaults.standard.stringArray(forKey: key) ?? cached
        // Keep a cursor even when notifications are disabled. Never alert for an initial history import.
        var seen = previous ?? []
        let additions = messages.filter { !seen.contains($0.id) }
        seen.append(contentsOf: additions.map(\.id))
        UserDefaults.standard.set(Array(seen.suffix(128)), forKey: key)
        guard previous != nil, Self.enabled(.replies), !remoteCoach, let last = additions.last else { return }
        var data = ["route": "chat", "pair": pair]
        data["report"] = reportID
        await present(id: "reply-" + pair + "-" + last.id, title: "教练回复了你",
                      body: String(last.text.prefix(150)), data: data)
    }

    private func present(id: String, title: String, body: String, data: [String: String]) async {
        let content = UNMutableNotificationContent()
        content.title = title; content.body = body; content.sound = .default
        content.userInfo = data
        content.threadIdentifier = data["route"] ?? "coach"
        try? await UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: id, content: content, trigger: nil))
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                           withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void) {
        completionHandler([.banner, .list, .sound])
    }
    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                           withCompletionHandler completionHandler: @escaping () -> Void) {
        let info = response.notification.request.content.userInfo
        let target = OpenTarget(route: info["route"] as? String ?? "report", pair: info["pair"] as? String,
                                reportID: info["report"] as? String, account: info["account"] as? String,
                                day: info["day"] as? String, slot: info["slot"] as? String)
        Task { @MainActor in self.target = target; completionHandler() }
    }
}
