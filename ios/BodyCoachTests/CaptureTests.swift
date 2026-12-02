import XCTest
import Photos
import UIKit
@testable import BodyCoach

final class CaptureTests: XCTestCase {
    func testMealAlertsUseCumulativeIntakeAndSkipSatisfiedSlots() throws {
        let read = try Beijing.start("2020-11-27").addingTimeInterval(10 * 3600)
        let goals = ["energy": 2400.0, "protein": 150, "carb": 260, "fat": 80, "water": 2000]
        let intake = ["energy": 1250.0, "protein": 80, "carb": 140, "fat": 44, "water": 1200]
        XCTAssertEqual(MealSlot.all.map { $0.hour * 60 + $0.minute }, [480, 660, 1020, 1170])
        XCTAssertNil(MealSlot.all[1].reminder(targets: goals, actual: intake, asOf: read))
        let body = try XCTUnwrap(MealSlot.all[3].reminder(targets: goals, actual: intake, asOf: read))
        for word in ["10:00", "蛋白质", "碳水", "饮水", "无糖酸奶"] { XCTAssertTrue(body.contains(word)) }
        XCTAssertNil(MealSlot.all[3].reminder(targets: goals, actual: [:], asOf: read))
    }

    func testBarkLinksOpenOnlyInternalDestinations() throws {
        let today = "2020-11-29"
        func route(_ text: String) -> FoodNoteLink? { URL(string: text).flatMap { FoodNoteLink($0, today: today) } }
        XCTAssertEqual(route("foodnote://meal-progress?day=2020-11-27&slot=1930"),
                       .progress(MealProgressRoute(day: "2020-11-27", slot: "1930")))
        XCTAssertEqual(route("foodnote://meal-progress"), .progress(MealProgressRoute(day: today)))
        XCTAssertEqual(route("foodnote://report?kind=weekly&day=2020-11-29"),
                       .report(ReportRoute(id: "weekly/2020-11-29")))
        XCTAssertEqual(route("foodnote://coach"), .report(ReportRoute(id: "", chat: true)))
        for invalid in ["https://meal-progress", "foodnote://meal-progress?day=2020-11-31",
                        "foodnote://meal-progress?day=2020-11-29&day=2020-11-28", "foodnote://meal-progress?slot=0000",
                        "foodnote://future", "foodnote://coach?write=true", "foodnote://report?kind=unknown&day=2020-11-29"] {
            XCTAssertNil(route(invalid), invalid)
        }
    }

    func testPhotoRequestPreservesOrderAndValidatesCropSource() throws {
        let note = "图 1 餐前，图 2 餐后，图 3 是包装表"
        let data = [Data([1, 2]), Data([3, 4]), Data([5, 6])]
        let content = PhotoRecognition.imageContent(data, clues: note)
        XCTAssertEqual(content.count, 7)
        XCTAssertEqual(content[0]["text"] as? String, note)
        for index in data.indices {
            XCTAssertEqual(content[1 + index * 2]["text"] as? String, "图 \(index + 1)")
            let file = try XCTUnwrap(content[2 + index * 2]["image_url"] as? [String: String])
            XCTAssertEqual(file["url"], "data:image/jpeg;base64," + data[index].base64EncodedString())
        }
        let output = Data("""
        {"items":[{"name":"燕麦","grams":28,"printed":{"photoIndex":3,"box":[0.1,0.2,0.3,0.4]}},
                  {"name":"酸奶","grams":40,"printed":{"photoIndex":5,"box":[0.1,0.2,0.3,0.4]}}]}
        """.utf8)
        let parsed = try PhotoRecognition.decode(output, photoCount: 3, saved: [])
        XCTAssertEqual(parsed[0].photoIndex, 2)
        XCTAssertNil(parsed[1].photoIndex)
        XCTAssertEqual(parsed[0].part.grams, 28)
        XCTAssertEqual(try PhotoRecognition.decode(output, photoCount: 1, saved: [])[0].photoIndex, 0)
    }

    @MainActor func testDraftQuantityAcceptsClearZeroAndFraction() {
        for entry in ["", "0", "0.", "0.5", ".5"] {
            XCTAssertEqual(QuantityField.normalized(entry, decimalSeparator: "."), entry)
        }
        XCTAssertEqual(QuantityField.normalized("０,５", decimalSeparator: ","), "0.5")
        XCTAssertNil(QuantityField.normalized("0..5", decimalSeparator: "."))
        XCTAssertNil(QuantityField.normalized("-0.5", decimalSeparator: "."))
    }

    func testMealSearchAndRecognitionCheckpointsSurviveRelaunch() throws {
        var meal = Meal()
        meal.photoID = UUID()
        meal.pendingRecognition = MealRecognitionRequest(note: "只吃半碗", photoID: meal.photoID)
        var item = Portion(keyword: "米饭", grams: 70)
        item.pendingLookup = "米饭"
        meal.parts = [item]
        let copy = try JSONDecoder().decode(Meal.self, from: JSONEncoder().encode(meal))
        XCTAssertEqual(copy.pendingRecognition?.id, meal.pendingRecognition?.id)
        XCTAssertEqual(copy.pendingRecognition?.photoID, meal.photoID)
        XCTAssertEqual(copy.parts.first?.pendingLookup, "米饭")
        var old = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(meal)) as? [String: Any])
        old.removeValue(forKey: "pendingRecognition")
        let legacy = try JSONDecoder().decode(Meal.self, from: JSONSerialization.data(withJSONObject: old))
        XCTAssertNil(legacy.pendingRecognition)
        XCTAssertEqual(legacy.state, .draft)
    }
    func testRejectsIncompleteReportDownload() throws {
        let report = CoachReport(kind: .daily, day: "2020-11-22", version: String(repeating: "0", count: 64),
                                 updated: "2020-11-22T09:00:00+08:00", html: "少了一行")
        XCTAssertThrowsError(try report.validate())
    }

    #if targetEnvironment(simulator)
    @MainActor func testPairIsolatedCoachInterface() async throws {
        let file = try Disk.file("report-ui-pair.json")
        try XCTSkipUnless(FileManager.default.fileExists(atPath: file.path), "Requires UI fixture")
        let code = try String(contentsOf: file, encoding: .utf8)
        _ = try await Connection.pair(code)
        let reports = CoachReports()
        reports.schedule()
        let until = Date().addingTimeInterval(15)
        while reports.items["nightly/2020-11-22"] == nil, Date() < until { try await Task.sleep(for: .milliseconds(150)) }
        XCTAssertNotNil(reports.items["nightly/2020-11-22"])
    }

    @MainActor func testPairedReportDownloadRevisionAndOfflineCache() async throws {
        let fixture = try Disk.file("report-test-pair.json")
        try XCTSkipUnless(FileManager.default.fileExists(atPath: fixture.path), "Requires an isolated report test receiver.")
        let code = try String(contentsOf: fixture, encoding: .utf8)
        let conn = try await Connection.pair(code)
        let reports = CoachReports()
        let key = "daily/2020-11-22"
        func waitFor(_ phrase: String) async throws {
            let deadline = Date().addingTimeInterval(25)
            while reports.items[key]?.html.contains(phrase) != true && Date() < deadline {
                try await Task.sleep(for: .milliseconds(150))
            }
            XCTAssertTrue(reports.items[key]?.html.contains(phrase) == true, reports.status)
        }
        reports.schedule()
        try await waitFor("第一版工作组安排")
        let first = try XCTUnwrap(reports.items[key]?.version)
        // 后端在这个独立夹具中发布修订，设备没有新增健康样本。
        _ = try await conn.post("fixture/revise", body: Data("{}".utf8), authenticated: true)
        reports.schedule()
        try await waitFor("观察工作组余力")
        let revision = try XCTUnwrap(reports.items[key])
        XCTAssertNotEqual(first, revision.version)
        XCTAssertNotNil(reports.items["weekly/2020-11-22"])
        XCTAssertTrue(reports.items["nightly/2020-11-22"]?.html.contains("主动作的末组余力") == true)
        let draftJSON = try await conn.post("v1/coach/plan", body: Data("{\"day\":\"2020-11-22\"}".utf8), authenticated: true)
        let draft = try XCTUnwrap(JSONSerialization.jsonObject(with: draftJSON) as? [String:Any])
        let draftID = try XCTUnwrap(draft["id"] as? String)
        let confirmation = try JSONSerialization.data(withJSONObject: ["id":draftID,"confirmed":true])
        for _ in 0..<2 {
            let result = try await conn.post("v1/coach/confirm", body: confirmation, authenticated: true)
            let reply = try XCTUnwrap(JSONSerialization.jsonObject(with: result) as? [String:Any])
            XCTAssertEqual(reply["state"] as? String, "done")
            XCTAssertEqual((reply["receipt"] as? [String:Any])?["verified"] as? Bool, true)
        }
        let live = try Disk.file("report-live-chat.flag")
        if FileManager.default.fileExists(atPath: live.path) {
            let id = UUID().uuidString.lowercased()
            let phrase = "食记连通 " + String(id.prefix(8))
            let check = "这是设备收发测试，请仅回复「" + phrase + "」。"
            let payload: [String:Any] = ["id":id,"kind":"daily","day":"2020-11-22","text":check,"feedback":false]
            for _ in 0..<2 {
                _ = try await conn.post("v1/coach/message", body: JSONSerialization.data(withJSONObject: payload), authenticated: true)
            }
            var delivered = false
            let until = Date().addingTimeInterval(150)
            while !delivered && Date() < until {
                let raw = try await conn.post("v1/coach/chat", body: Data("{}".utf8), authenticated: true)
                let snap = try XCTUnwrap(JSONSerialization.jsonObject(with: raw) as? [String:Any])
                let requests = snap["requests"] as? [[String:Any]] ?? []
                let messages = snap["messages"] as? [[String:Any]] ?? []
                let state = requests.first { $0["id"] as? String == id }?["state"] as? String
                if state == "error" { XCTFail("共享教练会话返回错误"); break }
                let originals = messages.filter { ($0["requestID"] as? String) == id }
                delivered = state == "done" && originals.count == 1 && messages.contains { ($0["role"] as? String) == "coach" && ($0["text"] as? String)?.contains(phrase) == true }
                if !delivered { try await Task.sleep(for: .seconds(3)) }
            }
            XCTAssertTrue(delivered, "手机应在同一日报会话中读回对这条消息的回复")
        }
        _ = try await conn.post("fixture/offline", body: Data("{}".utf8), authenticated: true)
        let reopened = CoachReports()
        XCTAssertEqual(reopened.items[key]?.html, revision.html)
    }
    #endif

    @MainActor func testCameraDelegateKeepsFullDimensionsAndCancellation() throws {
        let picture = UIGraphicsImageRenderer(size: CGSize(width: 128, height: 96)).image { context in
            UIColor.orange.setFill(); context.fill(CGRect(x: 0,y: 0,width: 128,height: 96))
        }
        var delivered: [Data?] = []
        let delegate = MealCamera.Coordinator { delivered.append($0) }
        let picker = UIImagePickerController()
        delegate.imagePickerController(picker, didFinishPickingMediaWithInfo: [.originalImage: picture])
        let encoded = try XCTUnwrap(delivered.first ?? nil)
        XCTAssertEqual(UIImage(data: encoded)?.cgImage?.width,picture.cgImage?.width)
        XCTAssertEqual(UIImage(data: encoded)?.cgImage?.height,picture.cgImage?.height)
        delegate.imagePickerControllerDidCancel(picker)
        XCTAssertNil(delivered.last ?? nil)
    }

    #if targetEnvironment(simulator)
    @MainActor func testCaptionIdentifiesTheSamePhotographedLabel() throws {
        let file = try Disk.file("food-labels.json")
        let snapshot = try? Data(contentsOf: file)
        defer {
            if let snapshot { try? snapshot.write(to: file, options: .atomic) }
            else { try? FileManager.default.removeItem(at: file) }
        }
        let library = LabelLibrary()
        var label = FoodLabel()
        label.name = "小圆饼"; label.photoHash = FoodLabel.digest(Data("test image".utf8))
        label.values = ["energy": 365, "protein": 1, "fat": 2, "carb": 4]
        let original = try library.save(label)
        let named = try library.identify(original, as: "样品谷物饼", photoHash: label.photoHash, caption: "我吃了四块样品谷物饼")
        XCTAssertEqual(named.id, original.id)
        XCTAssertEqual(named.name, "样品谷物饼")
        XCTAssertTrue(named.aliases?.contains("小圆饼") == true)
        let generic = try library.identify(named, as: "饼干", photoHash: label.photoHash, caption: "四块")
        XCTAssertEqual(generic.name, named.name)
    }

    @MainActor func testPhotoWithoutModelSurvivesRelaunchAndCanBeRemoved() throws {
        try XCTSkipUnless(try Credentials.current().aiKey.isEmpty, "Requires an unconfigured simulator.")
        let files = try ["meals.json", "photo-inbox.json"].map { try Disk.file($0) }
        let snapshot = files.map { try? Data(contentsOf: $0) }
        defer {
            for (url, bytes) in zip(files, snapshot) {
                if let bytes { try? bytes.write(to: url, options: .atomic) }
                else { try? FileManager.default.removeItem(at: url) }
            }
        }
        let sync = SyncEngine()
        let first = AppModel(sync: sync)
        first.fresh()
        first.edit { $0.photoNote = "四块样品谷物饼" }
        let image = UIGraphicsImageRenderer(size: CGSize(width: 64, height: 48)).image { ctx in
            UIColor.orange.setFill(); ctx.fill(CGRect(x: 0, y: 0, width: 64, height: 48))
        }
        let bytes = try XCTUnwrap(image.jpegData(compressionQuality: 0.9))
        first.setImage(bytes)
        let id = try XCTUnwrap(first.meal.photoID)
        let restored = AppModel(sync: sync)
        restored.resumePhotos()
        XCTAssertEqual(restored.meal.photoID, id)
        XCTAssertEqual(restored.meal.photoNote, "四块样品谷物饼")
        XCTAssertEqual(restored.currentPhoto, bytes)
        restored.removePhoto()
        XCTAssertNil(restored.meal.photoID)
        XCTAssertFalse(FileManager.default.fileExists(atPath: try Disk.file("meal-photo-" + id.uuidString + ".image").path))
    }

    @MainActor func testMultiPhotoDraftSurvivesRelaunchAndCanBeRemoved() async throws {
        try XCTSkipUnless(try Credentials.current().aiKey.isEmpty, "Requires an unconfigured simulator.")
        let files = try ["meals.json", "photo-inbox.json"].map(Disk.file)
        let snapshot = files.map { try? Data(contentsOf: $0) }
        defer {
            for (url, bytes) in zip(files, snapshot) {
                if let bytes { try? bytes.write(to: url, options: .atomic) }
                else { try? FileManager.default.removeItem(at: url) }
            }
        }
        let photos = try [UIColor.orange, .blue].map { tint in
            let image = UIGraphicsImageRenderer(size: CGSize(width: 64, height: 48)).image { ctx in
                tint.setFill(); ctx.fill(CGRect(x: 0, y: 0, width: 64, height: 48))
            }
            return try XCTUnwrap(image.jpegData(compressionQuality: 0.9))
        }
        let first = AppModel(sync: SyncEngine())
        first.fresh()
        first.importPhotos(count: photos.count) { photos[$0] }
        for _ in 0..<60 where first.busy { try await Task.sleep(for: .milliseconds(50)) }
        XCTAssertEqual(first.images.count, 2)
        XCTAssertFalse(first.hasPendingMealReads)
        let id = try XCTUnwrap(first.meal.photoID)
        first.edit { $0.photoNote = "图 1 餐前，图 2 餐后" }
        let restored = AppModel(sync: SyncEngine())
        restored.resumePhotos()
        XCTAssertEqual(restored.meal.photoID, id)
        XCTAssertEqual(restored.meal.photoNote, "图 1 餐前，图 2 餐后")
        XCTAssertEqual(restored.photo(at: 0), photos[0])
        XCTAssertEqual(restored.photo(at: 1), photos[1])
        restored.removePhoto()
        XCTAssertNil(restored.meal.photoID)
        XCTAssertNil(restored.photo(at: 0))
        XCTAssertFalse(FileManager.default.fileExists(atPath: try Disk.file("meal-photo-" + id.uuidString + "-2.image").path))
    }

    @MainActor func testDeletedLibraryLabelKeepsExistingDraftSnapshot() throws {
        let file = try Disk.file("food-labels.json")
        let snapshot = try? Data(contentsOf: file)
        defer {
            if let snapshot { try? snapshot.write(to: file, options: .atomic) }
            else { try? FileManager.default.removeItem(at: file) }
        }
        let library = LabelLibrary()
        var label = FoodLabel()
        label.name = "测试酸奶"
        label.values = ["energy": 500, "protein": 5, "carb": 7, "fat": 2]
        let saved = try library.save(label)
        let draft = Portion(keyword: saved.title, grams: 80, label: saved)
        try library.delete(saved.id)
        XCTAssertTrue(library.hasSyncData)
        XCTAssertTrue(library.matches(saved.name).isEmpty)
        XCTAssertFalse(LabelLibrary().labels.contains(where: { $0.id == saved.id }))
        XCTAssertThrowsError(try library.save(saved))
        XCTAssertTrue(draft.ready)
        XCTAssertEqual(draft.label?.per100?.protein, 5)
    }

    @MainActor func testAddOnlyPhotoLibraryDecision() async throws {
        let status = PHPhotoLibrary.authorizationStatus(for: .addOnly)
        try XCTSkipIf(status == .notDetermined, "Set the simulator's photos-add permission to grant or deny.")
        let image = UIGraphicsImageRenderer(size: CGSize(width: 64, height: 48)).image { ctx in
            UIColor.orange.setFill(); ctx.fill(CGRect(x: 0,y: 0,width: 64,height: 48))
        }
        let bytes = try XCTUnwrap(image.jpegData(compressionQuality: 0.95))
        if status == .authorized || status == .limited {
            try await MealCamera.save(bytes)
        } else {
            do { try await MealCamera.save(bytes); XCTFail("A denied photo addition should report the permission.") }
            catch { XCTAssertTrue(error.localizedDescription.contains("添加照片")) }
        }
    }
    #endif
}
