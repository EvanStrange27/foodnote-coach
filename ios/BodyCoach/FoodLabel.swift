import Foundation
import CryptoKit

struct FoodMeasure: Codable, Hashable, Identifiable {
    var name: String
    var grams: Double
    var id: String { name }
    static let gram = Self(name: "克", grams: 1)

    static func catalog(_ data: Data) -> [Self] {
        let rows = (try? JSONSerialization.jsonObject(with: data)) as? [[String: Any]] ?? []
        var result = [gram]
        for row in rows {
            guard let name = row["unit"] as? String, !name.isEmpty, name != "g",
                  !result.contains(where: { $0.name == name }),
                  let weight = Double("\(row["gram"] ?? "")"), weight.isFinite, weight > 0,
                  let count = Double("\(row["count"] ?? 1)"), count.isFinite, count > 0 else { continue }
            result.append(Self(name: name, grams: weight / count))
        }
        return result
    }
}

enum LabelBasis: String, CaseIterable, Codable {
    case grams, ml, serving
    var title: String {
        switch self { case .grams: return "克"; case .ml: return "毫升"; case .serving: return "份" }
    }
}

struct LabelRow: Codable, Equatable {
    var name: String
    var key: String?
    var amount: Double?
    var unit: String?
    var nrv: Double?
    enum CodingKeys: String, CodingKey { case name, key, amount, unit, nrv }
    init(from decoder: Decoder) throws {
        let info = try decoder.container(keyedBy: CodingKeys.self)
        key = try? info.decode(String.self, forKey: .key)
        name = (try? info.decode(String.self, forKey: .name)) ?? key ?? "未命名项目"
        unit = try? info.decode(String.self, forKey: .unit)
        func numeric(_ field: CodingKeys) -> Double? {
            let value: Double?
            if let n = try? info.decode(Double.self, forKey: field) { value = n }
            else if var s = try? info.decode(String.self, forKey: field) {
                s = s.trimmingCharacters(in: .whitespaces)
                if field == .nrv { s = s.trimmingCharacters(in: CharacterSet(charactersIn: "%％")) }
                value = Double(s)
            } else { value = nil }
            return value.flatMap { $0.isFinite && $0 >= 0 ? $0 : nil }
        }
        amount = numeric(.amount); nrv = numeric(.nrv)
    }
}

struct FoodLabel: Codable, Identifiable, Equatable {
    var id = UUID()
    var revision = 1
    var name = ""
    var basis: LabelBasis = .grams
    var basisAmount = 100.0
    // Mass of the entire printed reference quantity for a volume or serving label.
    var basisGrams: Double?
    var energyUnit = "kJ"
    var values: [String: Double] = [:]
    var measures: [FoodMeasure] = []
    var cropHash: String?
    var photoHash: String?
    var photoBox: [Double]?
    var aliases: [String]?
    var rows: [LabelRow]?
    var basisKnown = true

    static let fields = [("energy", "能量"), ("protein", "蛋白质"), ("fat", "脂肪"), ("carb", "碳水化合物"),
                         ("saturatedFat", "饱和脂肪"), ("transFat", "反式脂肪酸"), ("sugar", "糖"), ("sodium", "钠"), ("fiber", "膳食纤维")]
    var title: String { name.isEmpty ? "待命名的包装食品" : name }
    var reference: String { basisKnown ? "每 \(basisAmount.formatted()) \(basis.title)" : "待核对表头" }
    var per100: Nutrients? {
        guard basisKnown, basisAmount.isFinite, basisAmount > 0,
              let mass = basis == .grams ? basisAmount : basisGrams, mass.isFinite, mass > 0,
              let energy = values["energy"], let protein = values["protein"], let fat = values["fat"],
              let carb = values["carb"], ["kJ", "kcal"].contains(energyUnit),
              [energy, protein, fat, carb].allSatisfy({ $0.isFinite && $0 >= 0 }) else { return nil }
        return Nutrients(cal: energyUnit == "kJ" ? energy / 4.184 : energy, protein: protein, fat: fat, carb: carb).scaled(100 / mass)
    }
    var ready: Bool { !name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && per100 != nil }
    var summary: String {
        guard let n = per100 else { return reference + " · 待补全" }
        func f(_ value: Double) -> String { value.formatted(.number.precision(.fractionLength(0...2))) }
        return "每 100 克 \(f(n.cal)) kcal · 蛋白质 \(f(n.protein)) g · 脂肪 \(f(n.fat)) g · 碳水 \(f(n.carb)) g"
    }
    var availableMeasures: [FoodMeasure] {
        var list = [FoodMeasure.gram] + measures.filter { $0.name != "克" && $0.grams.isFinite && $0.grams > 0 }
        if basisKnown, basis != .grams, basisAmount > 0, let g = basisGrams, g > 0, !list.contains(where: { $0.name == basis.title }) {
            list.append(FoodMeasure(name: basis.title, grams: g / basisAmount))
        }
        return list
    }
    var apiFood: [String: Any]? {
        guard ready, let n = per100 else { return nil }
        let units = availableMeasures.dropFirst().map { ["unit": $0.name, "count": "1", "gram": $0.grams] as [String: Any] }
        return ["name": name, "units": units, "ntr": ["cal": n.cal, "protein": n.protein, "fat": n.fat, "carb": n.carb,
                                                       "foodpic": "", "foodUnit": units] as [String: Any]]
    }
    static func normalized(_ s: String) -> String {
        s.folding(options: [.caseInsensitive, .widthInsensitive], locale: Locale(identifier: "zh_CN"))
            .components(separatedBy: CharacterSet.alphanumerics.inverted).joined()
    }
    func sameRecipe(as other: Self) -> Bool {
        let printed = rows ?? [], comparison = other.rows ?? []
        func dailyValues(_ rows: [LabelRow]) -> [String: Double] {
            rows.reduce(into: [:]) { values, row in
                if let key = row.key, let nrv = row.nrv { values[key] = nrv }
            }
        }
        return basisKnown == other.basisKnown && basis == other.basis && basisAmount == other.basisAmount &&
        (basis == .grams || basisGrams == other.basisGrams) && energyUnit == other.energyUnit && values == other.values &&
        Set(measures) == Set(other.measures) && dailyValues(printed) == dailyValues(comparison) &&
        printed.filter { $0.key == nil } == comparison.filter { $0.key == nil }
    }
    static func digest(_ bytes: Data) -> String { SHA256.hash(data: bytes).map { String(format: "%02x", $0) }.joined() }
    mutating func attachCrop(_ bytes: Data) throws {
        let hash = Self.digest(bytes)
        let url = try Self.cropURL(hash)
        if !FileManager.default.fileExists(atPath: url.path) {
            try bytes.write(to: url, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
        }
        cropHash = hash
    }
    static func cropURL(_ hash: String) throws -> URL {
        guard hash.count == 64, hash.allSatisfy({ "0123456789abcdef".contains($0) }) else { throw AppIssue("标签裁图标识无效。") }
        return try Disk.file("label-" + hash + ".jpg")
    }
}
