import Foundation

// Run on macOS with the production Models, FoodLabel, FoodAPI and LabelPhoto source files.
@main struct FoodModelTests {
    static func main() throws {
        let sample = Data(#"{"items":[{"name":"包装样品","grams":40,"unit":"块","count":4,"printed":{"basis":"grams","basisAmount":100,"rows":[{"name":"能量","key":"energy","amount":418.4,"unit":"kJ","nrv":5},{"name":"蛋白质","key":"protein","amount":4,"unit":"g"},{"name":"脂肪","key":"fat","amount":3,"unit":"g"},{"name":"碳水","key":"carb","amount":12,"unit":"g"},{"name":"反式脂肪","key":"transFat","amount":0,"unit":"g"},{"name":"钠","key":"sodium","amount":0.12,"unit":"g"}]}}]}"#.utf8)
        let p = try PhotoRecognition.decode(sample, hasPhoto: true, saved: [])[0].part
        guard let label = p.label, let n = label.per100 else { throw AppIssue("包装未读出。") }
        let unidentified = Data(#"{"items":[{"name":null,"printed":{"basis":"grams","basisAmount":100,"rows":[]}}]}"#.utf8)
        let unnamed = try PhotoRecognition.decode(unidentified, hasPhoto: true, saved: [])[0].part
        precondition(unnamed.label?.name == "" && !unnamed.ready)
        let repeatMeal = try JSONSerialization.data(withJSONObject: ["items": [["labelID": label.id.uuidString, "grams": 50] as [String: Any]]])
        let reused = try PhotoRecognition.decode(repeatMeal, hasPhoto: false, saved: [label])[0].part
        precondition(reused.label?.id == label.id && reused.grams == 50)
        precondition(abs(n.cal - 100) < 1e-8 && label.values["sodium"] == 120 && label.values["transFat"] == 0)
        precondition(label.values["sugar"] == nil && p.quantity == 4 && p.measure.grams == 10 && label.measures.isEmpty)
        var volume = label
        volume.basis = .ml; volume.basisAmount = 250; volume.basisGrams = nil
        precondition(volume.per100 == nil)
        volume.basisGrams = 200
        precondition(volume.availableMeasures.last?.grams == 0.8 && volume.per100?.protein == 2)
        var incomplete = label; incomplete.values.removeValue(forKey: "fat")
        precondition(!incomplete.ready)
        var fortified = label
        let extra = try JSONDecoder().decode(LabelRow.self, from: Data(#"{"name":"维生素C","amount":"15","unit":"mg","nrv":"15%"}"#.utf8))
        fortified.rows?.append(extra)
        precondition(extra.nrv == 15 && !fortified.sameRecipe(as: label))
        let rice = CatalogFood(id: "rice", name: "米饭", nutrition: Nutrients(cal: 124, protein: 2, fat: 1, carb: 25),
                               ntr: Data(), units: Data(#"[{"unit":"碗","gram":"150"}]"#.utf8))
        let bowl = Portion(keyword: "米饭", grams: 75, choices: [rice], selectedID: "rice", unitName: "碗")
        precondition(bowl.quantity == 0.5 && bowl.nutrition?.scaled(bowl.grams / 100).cal == 93)
        let legacy = Data(#"{"id":"AB12EF34-AB12-4E00-AE10-012345678901","day":"2026-01-01","kind":"snack","state":"draft","parts":[{"id":"AB12EF34-AB12-4E00-AE10-012345678902","grams":100,"keyword":"谷物","note":"","choices":[],"selectedID":""}]}"#.utf8)
        var meal = try JSONDecoder().decode(Meal.self, from: legacy)
        precondition(meal.kindName == "中午加餐" && meal.parts[0].measure == .gram)
        for snack in SnackTime.allCases { meal.snackTime = snack; precondition(meal.apiKind == snack.rawValue) }
        meal.parts = [p,bowl]; precondition(meal.ready && abs(meal.total.cal - 133) < 1e-8)
        if CommandLine.arguments.count == 4 {
            let urls = CommandLine.arguments.dropFirst().map { URL(fileURLWithPath: $0) }
            let actual = try PhotoRecognition.decode(Data(contentsOf: urls[0]), hasPhoto: true, saved: [])[0]
            guard var item = actual.part.label, let verified = item.per100,
                  let crop = try LabelPhoto.crop(Data(contentsOf: urls[1]), box: actual.box) else { throw AppIssue("样本或裁图无效。") }
            precondition(abs(verified.cal - 1673.6/4.184) < 0.0001 && verified.protein == 10 && verified.fat == 14 && verified.carb == 60)
            precondition(item.rows?.count == 8 && actual.part.quantity == 4 && item.values["sodium"] == 200)
            item.cropHash = FoodLabel.digest(crop)
            struct Packet: Encodable { let label: FoodLabel; let crop: Data }
            try JSONEncoder().encode(Packet(label: item,crop: crop)).write(to: urls[2])
            print("Verified eight real model rows, four pieces, normalized energy and crop digest.")
        }
        print("Food model, unit, snack and migration checks passed.")
    }
}
