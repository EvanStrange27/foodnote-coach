import Foundation
import Security
import CryptoKit

struct AppIssue: LocalizedError {
    let message: String
    init(_ message: String) { self.message = message }
    var errorDescription: String? { message }
}

enum Beijing {
    static let zone = TimeZone(identifier: "Asia/Shanghai")!
    static var calendar: Calendar {
        var result = Calendar(identifier: .gregorian)
        result.timeZone = zone
        return result
    }
    static func day(_ date: Date) -> String {
        let parts = calendar.dateComponents([.year, .month, .day], from: date)
        return String(format: "%04d-%02d-%02d", parts.year!, parts.month!, parts.day!)
    }
    static func start(_ key: String) throws -> Date {
        let fields = key.split(separator: "-").compactMap { Int($0) }
        guard fields.count == 3, let date = calendar.date(from: DateComponents(year: fields[0], month: fields[1], day: fields[2])),
              day(date) == key else { throw AppIssue("日期格式有误。") }
        return date
    }
    static func add(_ days: Int, to date: Date) -> Date { calendar.date(byAdding: .day, value: days, to: date)! }
    static func clock(_ date: Date) -> String {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = zone
        f.dateFormat = "HH:mm"
        return f.string(from: date)
    }
    static func range(_ from: Date, _ through: Date) -> Set<String> {
        var current = calendar.startOfDay(for: from)
        var keys = Set<String>()
        while current <= through {
            keys.insert(day(current))
            current = add(1, to: current)
        }
        return keys
    }
}

enum Disk {
    static func file(_ name: String) throws -> URL {
        let fm = FileManager.default
        var folder = try fm.url(for: .applicationSupportDirectory, in: .userDomainMask, appropriateFor: nil, create: true)
            .appendingPathComponent("BodyCoach", isDirectory: true)
        try fm.createDirectory(at: folder, withIntermediateDirectories: true)
        var values = URLResourceValues()
        values.isExcludedFromBackup = true
        try folder.setResourceValues(values)
        return folder.appendingPathComponent(name)
    }
    static func load<T: Decodable>(_ name: String, as type: T.Type) throws -> T? {
        let url = try file(name)
        guard FileManager.default.fileExists(atPath: url.path) else { return nil }
        return try JSONDecoder().decode(T.self, from: Data(contentsOf: url))
    }
    static func save<T: Encodable>(_ value: T, _ name: String) throws {
        try JSONEncoder().encode(value).write(to: file(name), options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
    }
}

enum Vault {
    static func read(_ key: String) throws -> Data? {
        var query = base(key)
        query[kSecReturnData] = true
        query[kSecMatchLimit] = kSecMatchLimitOne
        var item: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &item)
        if status == errSecItemNotFound { return nil }
        guard status == errSecSuccess, let data = item as? Data else { throw AppIssue("无法读取钥匙串（\(status)）。") }
        return data
    }
    static func base(_ key: String) -> [CFString: Any] {
        [kSecClass: kSecClassGenericPassword, kSecAttrService: "BodyCoach.local", kSecAttrAccount: key]
    }
    static func save(_ value: Data, _ key: String) throws {
        let query = base(key)
        let attrs: [CFString: Any] = [kSecValueData: value, kSecAttrAccessible: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly]
        var status = SecItemUpdate(query as CFDictionary, attrs as CFDictionary)
        if status == errSecItemNotFound {
            status = SecItemAdd(query.merging(attrs) { _, new in new } as CFDictionary, nil)
        }
        guard status == errSecSuccess else { throw AppIssue("无法保存钥匙串（\(status)）。") }
    }
}

struct Credentials: Codable {
    var food = ""
    var search = ""
    var base = "https://api.openai.com/v1"
    var model = "gpt-5.4"
    var aiKey = ""
    static func current() throws -> Self {
        guard let data = try Vault.read("credentials") else { return Self() }
        return try JSONDecoder().decode(Self.self, from: data)
    }
    func save() throws { try Vault.save(JSONEncoder().encode(self), "credentials") }
    var account: String { SHA256.hash(data: Data(food.utf8)).map { String(format: "%02x", $0) }.joined() }
    mutating func importGuide(_ text: String) throws {
        let section = try NSRegularExpression(pattern: #"(?ms)^# [^\n]*饮食数据[^\n]*\n(.*?)(?=^# |\z)"#)
        let full = NSRange(text.startIndex..., in: text)
        guard let match = section.firstMatch(in: text, range: full), let range = Range(match.range(at: 1), in: text) else {
            throw AppIssue("指南中没有找到饮食数据段。")
        }
        let body = String(text[range])
        let bearer = try NSRegularExpression(pattern: #"\bBearer[ \t]+([A-Za-z0-9._~-]+)"#)
        let found = bearer.matches(in: body, range: NSRange(body.startIndex..., in: body))
        var keys: [String] = []
        for hit in found {
            if let r = Range(hit.range(at: 1), in: body), !keys.contains(String(body[r])) { keys.append(String(body[r])) }
        }
        guard keys.count == 2 else { throw AppIssue("请核对指南中的个人饮食和官方搜索两项授权。") }
        food = keys[0]
        search = keys[1]
    }
}

struct Nutrients: Codable {
    var cal: Double = 0, protein: Double = 0, fat: Double = 0, carb: Double = 0
    func scaled(_ factor: Double) -> Self {
        Self(cal: cal * factor, protein: protein * factor, fat: fat * factor, carb: carb * factor)
    }
    static func + (a: Self, b: Self) -> Self {
        Self(cal: a.cal+b.cal, protein: a.protein+b.protein, fat: a.fat+b.fat, carb: a.carb+b.carb)
    }
    var healthValues: [String: Double] { ["energy": cal, "protein": protein, "fat": fat, "carbs": carb] }
}

struct CatalogFood: Identifiable, Codable {
    let id: String
    let name: String
    let nutrition: Nutrients
    let ntr: Data
    let units: Data

    static func suggestedID(for keyword: String, from foods: [Self]) -> String {
        func normalize(_ s: String) -> String {
            s.folding(options: [.caseInsensitive, .widthInsensitive], locale: Locale(identifier: "zh_CN"))
                .components(separatedBy: CharacterSet.alphanumerics.inverted).joined()
        }
        let wanted = normalize(keyword)
        guard !wanted.isEmpty else { return "" }
        if let exact = foods.first(where: { normalize($0.name) == wanted }) { return exact.id }
        let named = foods.filter { f in
            f.name.split(whereSeparator: \.isWhitespace).contains { normalize(String($0)) == wanted }
        }
        return named.count == 1 ? named[0].id : ""
    }
}
struct Portion: Identifiable, Codable {
    var pendingLookup: String? = nil
    var id = UUID()
    var keyword: String
    var grams: Double
    var note = ""
    var choices: [CatalogFood] = []
    var selectedID = ""
    var label: FoodLabel?
    var unitName: String?
    // A visual estimate belongs to this meal. Only verified package units enter the label library.
    var estimatedUnit: FoodMeasure?
    var labelCandidates: [UUID]?
    var selected: CatalogFood? { choices.first { $0.id == selectedID } }
    var name: String { label?.title ?? selected?.name ?? keyword }
    var nutrition: Nutrients? { label?.per100 ?? selected?.nutrition }
    var units: [FoodMeasure] {
        var list = label?.availableMeasures ?? selected.map { FoodMeasure.catalog($0.units) } ?? [.gram]
        if let unit = estimatedUnit, unit.grams > 0, !list.contains(where: { $0.name == unit.name }) { list.append(unit) }
        return list
    }
    var measure: FoodMeasure { units.first { $0.name == unitName } ?? .gram }
    var quantity: Double { grams / measure.grams }
    var servingText: String {
        let format = FloatingPointFormatStyle<Double>.number.precision(.fractionLength(0...2))
        let weight = "\(grams.formatted(format)) 克"
        return measure.name == "克" ? weight : "\(quantity.formatted(format)) \(measure.name) · \(weight)"
    }
    var ready: Bool { (label?.ready ?? (selected != nil)) && grams.isFinite && grams > 0 }
}
enum SnackTime: String, CaseIterable, Codable {
    case morning = "morning-added", noon = "noon-added", evening = "night-added", pre = "preworkout", post = "postworkout"
    static var current: Self {
        switch Beijing.calendar.component(.hour, from: Date()) {
        case 5..<11: return .morning
        case 11..<17: return .noon
        default: return .evening
        }
    }
    var name: String {
        switch self { case .morning: return "早上加餐"; case .noon: return "中午加餐"; case .evening: return "晚上加餐"
        case .pre: return "练前餐"; case .post: return "练后餐" }
    }
}
enum MealKind: String, CaseIterable, Codable {
    case breakfast, lunch, dinner, snack
    var name: String {
        switch self { case .breakfast: return "早餐"; case .lunch: return "午餐"; case .dinner: return "晚餐"; case .snack: return "加餐" }
    }
    static var now: Self {
        switch Beijing.calendar.component(.hour, from: Date()) {
        case 5..<10: return .breakfast
        case 10..<15: return .lunch
        case 17..<21: return .dinner
        default: return .snack
        }
    }
}
struct DayMetric: Codable, Equatable {
    let value: Double
    let source: String
}
struct WorkoutSummary: Codable, Equatable, Identifiable {
    let id: UUID, type: String, start: String, end: String, minutes: Double, source: String
    let avgHR: Double?, maxHR: Double?
}
struct HealthDay: Codable, Equatable {
    var day: String
    var metrics: [String: DayMetric] = [:]
    var workouts: [WorkoutSummary] = []
}
enum Submission: String, Codable { case draft, sending, uncertain, saved }
struct MealRecognitionRequest: Codable {
    var id = UUID()
    let note: String
    let photoID: UUID?
}
struct Meal: Codable, Identifiable {
    var id = UUID()
    var day = Beijing.day(Date())
    var kind = MealKind.now
    var snackTime: SnackTime? = SnackTime.current
    var parts: [Portion] = []
    var photoNote: String?
    var photoID: UUID?
    var pendingRecognition: MealRecognitionRequest?
    var state: Submission = .draft
    var owner: String?
    var baseline: [String: DayMetric]?
    var receipt: Data?
    var kindName: String { kind == .snack ? (snackTime ?? .noon).name : kind.name }
    var apiKind: String { kind == .snack ? (snackTime ?? .noon).rawValue : kind.rawValue }
    var total: Nutrients { parts.filter(\.ready).reduce(Nutrients()) { $0 + ($1.nutrition?.scaled($1.grams/100) ?? Nutrients()) } }
    var ready: Bool { !parts.isEmpty && parts.allSatisfy(\.ready) }
}
