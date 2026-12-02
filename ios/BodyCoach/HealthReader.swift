import HealthKit
import Foundation

struct MetricType {
    let key: String, name: String, label: String
    let id: HKQuantityTypeIdentifier
    let unit: HKUnit
    let dietary: Bool
    var type: HKQuantityType { HKObjectType.quantityType(forIdentifier: id)! }
}

final class HealthReader {
    let store = HKHealthStore()
    static let ml = HKUnit.literUnit(with: .milli)
    static let bpm = HKUnit.count().unitDivided(by: .minute())
    static let types = [
        MetricType(key: "water", name: "饮水", label: "mL", id: .dietaryWater, unit: ml, dietary: true),
        MetricType(key: "energy", name: "膳食能量", label: "kcal", id: .dietaryEnergyConsumed, unit: .kilocalorie(), dietary: true),
        MetricType(key: "protein", name: "蛋白质", label: "g", id: .dietaryProtein, unit: .gram(), dietary: true),
        MetricType(key: "fat", name: "脂肪", label: "g", id: .dietaryFatTotal, unit: .gram(), dietary: true),
        MetricType(key: "carbs", name: "碳水", label: "g", id: .dietaryCarbohydrates, unit: .gram(), dietary: true),
        MetricType(key: "fiber", name: "膳食纤维", label: "g", id: .dietaryFiber, unit: .gram(), dietary: true),
        MetricType(key: "sodium", name: "钠", label: "mg", id: .dietarySodium, unit: .gramUnit(with: .milli), dietary: true),
        MetricType(key: "weight", name: "最近体重", label: "kg", id: .bodyMass, unit: .gramUnit(with: .kilo), dietary: false),
        MetricType(key: "steps", name: "步数", label: "步", id: .stepCount, unit: .count(), dietary: false),
        MetricType(key: "active", name: "活动能量", label: "kcal", id: .activeEnergyBurned, unit: .kilocalorie(), dietary: false)
    ]
    let sleep = HKObjectType.categoryType(forIdentifier: .sleepAnalysis)!
    let heart = HKObjectType.quantityType(forIdentifier: .heartRate)!
    var observed: [HKSampleType] { Self.types.map(\.type) + [sleep, heart, HKObjectType.workoutType()] }
    private var observers: [HKObserverQuery] = []

    func authorize() async throws {
        guard HKHealthStore.isHealthDataAvailable() else { throw AppIssue("此设备未提供 HealthKit。") }
        try await store.requestAuthorization(toShare: [], read: Set(observed.map { $0 as HKObjectType }))
        UserDefaults.standard.set(true, forKey: "healthRequested")
    }
    static func isXunji(_ source: String) -> Bool {
        let term = UserDefaults.standard.string(forKey: "foodSource")?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        if !term.isEmpty { return source.components(separatedBy: " · ").contains(term) }
        return source.contains("训记") || source.lowercased().contains("xunji")
    }
    static func label(_ source: HKSource) -> String { source.name + " · " + source.bundleIdentifier }
    func observe(_ didChange: @escaping (@escaping () -> Void) -> Void) {
        guard observers.isEmpty, HKHealthStore.isHealthDataAvailable(),
              UserDefaults.standard.bool(forKey: "healthRequested") else { return }
        for type in observed {
            let query = HKObserverQuery(sampleType: type, predicate: nil) { _, completion, error in
                guard error == nil else { completion(); return }
                didChange(completion)
            }
            observers.append(query)
            store.execute(query)
            store.enableBackgroundDelivery(for: type, frequency: .hourly) { _, _ in }
        }
    }
    private func samples(_ type: HKSampleType, _ predicate: NSPredicate, limit: Int = HKObjectQueryNoLimit) async throws -> [HKSample] {
        try await withCheckedThrowingContinuation { cont in
            let query = HKSampleQuery(sampleType: type, predicate: predicate, limit: limit,
                                      sortDescriptors: [NSSortDescriptor(key: HKSampleSortIdentifierStartDate, ascending: false)]) {
                _, samples, error in
                if let error { cont.resume(throwing: error) } else { cont.resume(returning: samples ?? []) }
            }
            store.execute(query)
        }
    }
    private func statistics(_ spec: MetricType, _ pred: NSPredicate) async throws -> HKStatistics? {
        let options: HKStatisticsOptions = spec.dietary ? [.cumulativeSum, .separateBySource] : [.cumulativeSum]
        return try await withCheckedThrowingContinuation { cont in
            let q = HKStatisticsQuery(quantityType: spec.type, quantitySamplePredicate: pred, options: options) { _, stat, error in
                if let error, (error as NSError).domain != HKErrorDomain || (error as NSError).code != HKError.Code.errorNoData.rawValue {
                    cont.resume(throwing: error)
                } else { cont.resume(returning: stat) }
            }
            store.execute(q)
        }
    }
    func bounds(_ key: String) throws -> (Date, Date, NSPredicate) {
        let lo = try Beijing.start(key), hi = Beijing.add(1, to: lo)
        let pred = NSCompoundPredicate(andPredicateWithSubpredicates: [
            HKQuery.predicateForSamples(withStart: lo, end: hi, options: .strictStartDate),
            NSPredicate(format: "%K < %@", HKSampleSortIdentifierStartDate, hi as NSDate)
        ])
        return (lo, hi, pred)
    }
    func quantities(day: String, specs: [MetricType], onlyXunji: Bool = false) async throws -> [String: DayMetric] {
        let (_, _, pred) = try bounds(day)
        var result: [String: DayMetric] = [:]
        for spec in specs {
            if spec.key == "weight" {
                if let entry = try await samples(spec.type, pred, limit: 1).first as? HKQuantitySample {
                    result[spec.key] = DayMetric(value: entry.quantity.doubleValue(for: spec.unit), source: Self.label(entry.sourceRevision.source))
                }
            } else if let stats = try await statistics(spec, pred) {
                if spec.dietary {
                    let sources = (stats.sources ?? []).sorted { a, b in
                        let ap = Self.isXunji(Self.label(a)), bp = Self.isXunji(Self.label(b))
                        return ap != bp ? ap : a.bundleIdentifier < b.bundleIdentifier
                    }
                    for source in sources where !onlyXunji || Self.isXunji(Self.label(source)) {
                        if let value = stats.sumQuantity(for: source) {
                            result[spec.key] = DayMetric(value: value.doubleValue(for: spec.unit), source: Self.label(source))
                            break
                        }
                    }
                } else if let sum = stats.sumQuantity() {
                    result[spec.key] = DayMetric(value: sum.doubleValue(for: spec.unit), source: "Apple 健康统计")
                }
            }
        }
        return result
    }
    func audit(_ meal: Meal) async throws -> [String: DayMetric] {
        try await quantities(day: meal.day, specs: Self.types.filter { meal.total.healthValues.keys.contains($0.key) }, onlyXunji: true)
    }
    func summary(_ key: String) async throws -> HealthDay {
        let (lo, hi, pred) = try bounds(key)
        var metrics = try await quantities(day: key, specs: Self.types)
        let sleepPred = HKQuery.predicateForSamples(withStart: lo, end: hi)
        let segments = try await samples(sleep, sleepPred) as? [HKCategorySample] ?? []
        let asleep: Set<Int> = [HKCategoryValueSleepAnalysis.asleepUnspecified.rawValue,
                                HKCategoryValueSleepAnalysis.asleepCore.rawValue, HKCategoryValueSleepAnalysis.asleepDeep.rawValue,
                                HKCategoryValueSleepAnalysis.asleepREM.rawValue]
        let events = segments.filter { asleep.contains($0.value) && $0.startDate < hi && $0.endDate > lo }
        var slept: TimeInterval = 0, until = lo
        for item in events.sorted(by: { $0.startDate < $1.startDate }) {
            let start = max(lo, until, item.startDate), end = min(hi, item.endDate)
            if end > start { slept += end.timeIntervalSince(start); until = end }
        }
        if slept > 0 {
            let sources = Set(events.map { $0.sourceRevision.source.name }).sorted().joined(separator: "、")
            metrics["sleep"] = DayMetric(value: slept/60, source: String(("睡眠时段合并 · " + sources).prefix(150)))
        }
        let workouts = try await samples(HKObjectType.workoutType(), pred) as? [HKWorkout] ?? []
        return HealthDay(day: key, metrics: metrics, workouts: try await workoutSummaries(workouts))
    }

    func workoutSummaries(_ workouts: [HKWorkout]) async throws -> [WorkoutSummary] {
        var sessions: [WorkoutSummary] = []
        let iso = ISO8601DateFormatter()
        for w in workouts {
            let stats = w.statistics(for: heart)
            var avg = stats?.averageQuantity()?.doubleValue(for: Self.bpm), peak = stats?.maximumQuantity()?.doubleValue(for: Self.bpm)
            if avg == nil || peak == nil {
                let attached = try await samples(heart, HKQuery.predicateForObjects(from: w)) as? [HKQuantitySample] ?? []
                let values = attached.map { $0.quantity.doubleValue(for: Self.bpm) }
                if !values.isEmpty { avg = avg ?? values.reduce(0,+)/Double(values.count); peak = peak ?? values.max() }
            }
            let kinds: [HKWorkoutActivityType: String] = [.traditionalStrengthTraining: "力量训练", .functionalStrengthTraining: "功能性力量",
                                                         .walking: "步行", .running: "跑步", .cycling: "骑行", .swimming: "游泳"]
            sessions.append(WorkoutSummary(id: w.uuid, type: kinds[w.workoutActivityType] ?? "运动 \(w.workoutActivityType.rawValue)",
                                           start: iso.string(from: w.startDate), end: iso.string(from: w.endDate),
                                           minutes: w.duration/60, source: Self.label(w.sourceRevision.source), avgHR: avg, maxHR: peak))
        }
        return sessions.sorted { $0.id.uuidString < $1.id.uuidString }
    }
    struct Delta {
        let samples: [HKSample], deletedIDs: [UUID], anchor: HKQueryAnchor
        var deletions: Int { deletedIDs.count }
    }
    func changed(_ type: HKSampleType, since: Date?, anchor: Data?, limit: Int = 1500) async throws -> Delta {
        let old = try anchor.flatMap { try NSKeyedUnarchiver.unarchivedObject(ofClass: HKQueryAnchor.self, from: $0) }
        let pred = HKQuery.predicateForSamples(withStart: since, end: nil)
        return try await withCheckedThrowingContinuation { cont in
            let q = HKAnchoredObjectQuery(type: type, predicate: pred, anchor: old, limit: limit) { _, samples, deleted, next, error in
                if let error { cont.resume(throwing: error) }
                else if let next { cont.resume(returning: Delta(samples: samples ?? [], deletedIDs: deleted?.map(\.uuid) ?? [], anchor: next)) }
                else { cont.resume(throwing: AppIssue("健康数据游标暂不可用。")) }
            }
            store.execute(q)
        }
    }
}
