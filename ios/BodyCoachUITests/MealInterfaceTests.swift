import XCTest

final class MealInterfaceTests: XCTestCase {
    private var app: XCUIApplication!
    override func setUpWithError() throws {
        continueAfterFailure = false
        app = XCUIApplication()
        app.launchArguments = ["-AppleLanguages", "(zh-Hans)", "-AppleLocale", "zh_CN"]
        app.launch()
    }

    func testCameraButtonAndFiveSnackTimes() {
        let capture = app.buttons["capture-meal"]
        XCTAssertTrue(capture.waitForExistence(timeout: 10))
        XCTAssertTrue(capture.isHittable)
        app.buttons["加餐"].tap()
        let picker = app.buttons["snack-time"]
        XCTAssertTrue(picker.waitForExistence(timeout: 4))
        picker.tap()
        for word in ["早上加餐", "中午加餐", "晚上加餐", "练前餐", "练后餐"] {
            XCTAssertTrue(app.buttons[word].exists, word)
        }
        app.buttons["练前餐"].tap()
        XCTAssertTrue(picker.label.contains("练前餐") || (picker.value as? String)?.contains("练前餐") == true)
    }

    func testWindowFillsTheDisplay() {
        let window = app.windows.firstMatch.frame.size
        let screen = XCUIScreen.main.screenshot().image.size
        XCTAssertGreaterThan(window.width, 0)
        XCTAssertEqual(window.height / window.width, screen.height / screen.width, accuracy: 0.02)
    }

    func testEnterHalfAfterClearingQuantity() {
        let add = app.buttons["添加食物"]
        XCTAssertTrue(add.waitForExistence(timeout: 8))
        add.tap()
        let amount = app.textFields.matching(NSPredicate(format: "label CONTAINS %@", "食用数量")).firstMatch
        if !amount.isHittable { app.swipeDown() }
        XCTAssertTrue(amount.waitForExistence(timeout: 5))
        amount.coordinate(withNormalizedOffset: CGVector(dx: 0.97, dy: 0.5)).tap()
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 6))
        amount.typeText(String(repeating: XCUIKeyboardKey.delete.rawValue, count: 3))
        XCTAssertNotEqual(amount.value as? String, "100")
        amount.typeText("0")
        XCTAssertEqual(amount.value as? String, "0")
        amount.typeText(".5")
        XCTAssertEqual(amount.value as? String, "0.5")
    }

    func testReportsTabAndOfflineArchive() throws {
        app.tabBars.buttons["报告"].tap()
        XCTAssertTrue(app.navigationBars["教练报告"].waitForExistence(timeout: 5))
        let daily = app.buttons.containing(.staticText, identifier: "日报").firstMatch
        try XCTSkipUnless(daily.waitForExistence(timeout: 6), "Requires the report fixture cached on this simulator.")
        daily.tap()
        XCTAssertTrue(app.webViews.firstMatch.waitForExistence(timeout: 8))
        XCTAssertTrue(app.staticTexts["观察工作组余力"].waitForExistence(timeout: 8))
        app.buttons["report-back-daily/2020-11-22"].tap()
        app.buttons.containing(.staticText, identifier: "睡前报告").firstMatch.tap()
        XCTAssertTrue(app.buttons["report-coach"].waitForExistence(timeout: 5))
        XCTAssertTrue(app.staticTexts["请记录主动作的末组余力"].waitForExistence(timeout: 5))
        app.buttons["report-back-nightly/2020-11-22"].tap()
        app.buttons.containing(.staticText, identifier: "周报").firstMatch.tap()
        XCTAssertTrue(app.staticTexts["有两次同条件晨重"].waitForExistence(timeout: 5))
    }

    private func openLongCoachConversation() throws {
        app.tabBars.buttons["报告"].tap()
        let night = app.buttons.containing(.staticText, identifier: "睡前报告").firstMatch
        try XCTSkipUnless(night.waitForExistence(timeout: 5), "Requires the long conversation fixture.")
        night.tap()
        try XCTSkipUnless(app.webViews.staticTexts["会话滚动验收"].waitForExistence(timeout: 5),
                          "Requires the long conversation fixture.")
        app.buttons["report-coach"].tap()
    }

    private func visibleInTranscript(_ message: XCUIElement) -> Bool {
        let web = app.webViews.firstMatch
        guard web.exists, message.exists, !message.frame.isEmpty else { return false }
        return web.frame.contains(CGPoint(x: message.frame.midX, y: message.frame.midY))
    }

    private func waitForTranscript(_ condition: @escaping () -> Bool) {
        let wait = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in condition() }, object: nil)
        XCTAssertEqual(XCTWaiter.wait(for: [wait], timeout: 18), .completed)
    }

    func testCoachOpensAtBottomAndPreservesHistoryWhileRefreshing() throws {
        try openLongCoachConversation()
        let web = app.webViews.firstMatch
        let first = web.staticTexts["第一条历史留言"], last = web.staticTexts["最新一条训练反馈"]
        waitForTranscript { self.visibleInTranscript(last) }
        XCTAssertFalse(visibleInTranscript(first))
        let sync = web.staticTexts.matching(NSPredicate(format: "label BEGINSWITH %@", "验收同步次数 ")).firstMatch
        let versionAtBottom = sync.label
        waitForTranscript { sync.exists && sync.label != versionAtBottom && self.visibleInTranscript(last) }
        for _ in 0..<8 {
            if visibleInTranscript(first) { break }
            web.swipeDown(velocity: .fast)
        }
        waitForTranscript { self.visibleInTranscript(first) }
        XCTAssertFalse(visibleInTranscript(last))
        let versionAtTop = sync.label
        waitForTranscript { sync.exists && sync.label != versionAtTop && self.visibleInTranscript(first) }
        app.buttons["完成"].tap()
        app.buttons["report-coach"].tap()
        waitForTranscript { self.visibleInTranscript(last) }
        XCTAssertFalse(visibleInTranscript(first))
    }

    func testCoachOpensAtBottomWithCachedConversation() throws {
        try openLongCoachConversation()
        let web = app.webViews.firstMatch
        waitForTranscript { self.visibleInTranscript(web.staticTexts["最新一条训练反馈"]) }
        XCTAssertFalse(visibleInTranscript(web.staticTexts["第一条历史留言"]))
    }

    func testCoachFeedbackFormattingLinksRetryAndOfflineOutbox() throws {
        func showChat(checkReader: Bool = false) throws {
            app.tabBars.buttons["报告"].tap()
            let night = app.buttons.containing(.staticText, identifier: "睡前报告").firstMatch
            try XCTSkipUnless(night.waitForExistence(timeout: 5), "Requires the isolated report fixture.")
            night.tap()
            let coach = app.buttons["report-coach"]
            XCTAssertTrue(coach.waitForExistence(timeout:8))
            if checkReader {
                let reader = app.webViews.firstMatch
                XCTAssertTrue(app.staticTexts["report-title-nightly/2020-11-22"].waitForExistence(timeout:5))
                let sample = reader.staticTexts["已登记的第 1 个工作组，按最近实际重量与次数复核。"]
                if sample.exists && reader.frame.width >= 375 {
                    XCTAssertLessThan(sample.frame.height, 87, "简体中文段落应使用可读的本机字体")
                }
                XCTAssertFalse(app.tabBars.buttons["健康"].isHittable)
                XCTAssertEqual(app.buttons.matching(identifier:"report-coach").count,1)
                XCTAssertFalse(app.buttons["训练反馈"].exists)
                print("Reader height",reader.frame.height,"window height",app.windows.firstMatch.frame.height)
                XCTAssertGreaterThan(reader.frame.height,app.windows.firstMatch.frame.height*0.93)
                reader.swipeUp()
                let title = app.staticTexts["report-title-nightly/2020-11-22"]
                let gone = XCTNSPredicateExpectation(predicate:NSPredicate(format:"exists == false"),object:title)
                XCTAssertEqual(XCTWaiter.wait(for:[gone],timeout:5),.completed)
                XCTAssertTrue(coach.isHittable)
                reader.swipeDown()
                XCTAssertTrue(title.waitForExistence(timeout:5))
            }
            coach.tap()
        }
        try showChat(checkReader:true)
        XCTAssertTrue(app.buttons["消息类型"].waitForExistence(timeout:5))
        XCTAssertEqual(app.buttons["消息类型"].value as? String,"训练反馈")
        let reportLink = app.webViews.links["打开验收日报"]
        try XCTSkipUnless(reportLink.waitForExistence(timeout: 15), "Requires an isolated UI chat receiver.")
        XCTAssertTrue(app.webViews.staticTexts["复盘验收"].exists)
        XCTAssertFalse(app.staticTexts["**复盘验收**"].exists)
        let rendered = XCTAttachment(screenshot: app.screenshot())
        rendered.name = "coach-formatting"; rendered.lifetime = .keepAlways; add(rendered)
        reportLink.tap()
        XCTAssertTrue(app.staticTexts["report-title-daily/2020-11-22"].waitForExistence(timeout: 5))
        XCTAssertEqual(app.staticTexts["report-title-daily/2020-11-22"].label,"2020-11-22 日报")
        app.buttons["report-back-daily/2020-11-22"].tap()
        let retries = app.links.matching(identifier: "重发原消息")
        XCTAssertEqual(retries.count, 2)
        func waitForRetries(_ n: Int) {
            let expected = XCTNSPredicateExpectation(predicate: NSPredicate(format:"count == %d",n), object:retries)
            XCTAssertEqual(XCTWaiter.wait(for:[expected],timeout:15),.completed)
        }
        app.links.matching(identifier:"忽略").element(boundBy:1).tap()
        waitForRetries(1)
        XCTAssertFalse(app.webViews.staticTexts["第二条旧留言"].exists)
        app.buttons["已忽略（1）"].tap()
        let restore = app.links["恢复留言"]
        XCTAssertTrue(restore.waitForExistence(timeout:7))
        restore.tap()
        waitForRetries(2)
        let remove = app.links.matching(identifier:"删除").element(boundBy:1)
        remove.tap()
        var alert = app.alerts["删除这条失败留言？"]
        XCTAssertTrue(alert.waitForExistence(timeout:5))
        XCTAssertTrue(alert.staticTexts.containing(NSPredicate(format:"label CONTAINS %@","第二条旧留言")).firstMatch.exists)
        alert.buttons["取消"].tap()
        waitForRetries(2)
        remove.tap()
        alert = app.alerts["删除这条失败留言？"]
        alert.buttons["删除留言"].tap()
        waitForRetries(1)
        retries.firstMatch.tap()
        waitForRetries(0)
        XCTAssertFalse(app.webViews.staticTexts["第二条旧留言"].exists)
        let composer = app.textFields.firstMatch.exists ? app.textFields.firstMatch : app.textViews.firstMatch
        composer.tap()
        composer.typeText("offline-queue-test")
        app.buttons["发送"].tap()
        XCTAssertTrue(app.staticTexts["原消息已保存在手机，等待连接电脑。"].waitForExistence(timeout: 6))
        app.terminate()
        app.launch()
        try showChat()
        let sent = app.webViews.staticTexts["offline-queue-test"]
        XCTAssertTrue(sent.waitForExistence(timeout: 15))
        let local = app.staticTexts["我 · 手机待发送"]
        let gone = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: local)
        XCTAssertEqual(XCTWaiter.wait(for: [gone], timeout: 20), .completed)
        XCTAssertEqual(app.links.matching(identifier:"重发原消息").count,0)
        XCTAssertFalse(app.webViews.staticTexts["第二条旧留言"].exists)
    }

    func testUpgradeKeepsUnitsAndLibrary() throws {
        let picker = app.buttons["portion-unit"].firstMatch
        try XCTSkipUnless(picker.waitForExistence(timeout: 3), "Requires the 1.0.2 rice draft upgrade fixture.")
        picker.tap()
        app.buttons["碗"].tap()
        let amount = app.textFields.matching(NSPredicate(format: "label CONTAINS %@", "食用数量")).firstMatch
        XCTAssertEqual(amount.value as? String, "0.5")
        XCTAssertTrue(app.staticTexts["1 碗 折合 150 克 · 共 75 克"].exists)
        let library = app.buttons["从营养标签库添加"]
        if !library.isHittable { app.swipeUp() }
        library.tap()
        try XCTSkipUnless(app.staticTexts["样品谷物饼"].waitForExistence(timeout: 4), "Requires the packaging fixture.")
        app.buttons["查看营养表"].firstMatch.tap()
        XCTAssertTrue(app.navigationBars["核对营养表"].waitForExistence(timeout: 4))
        XCTAssertTrue(app.images["营养表裁图"].exists)
    }

    func testHealthRefreshAndDismissKeyboard() {
        app.tabBars.buttons["健康"].tap()
        XCTAssertTrue(app.datePickers.firstMatch.waitForExistence(timeout: 5))
        XCTAssertTrue(app.staticTexts["日期"].exists)
        XCTAssertFalse(app.staticTexts["Apple 健康 · 水的实际来源"].exists)
        app.buttons["刷新"].tap()
        app.tabBars.buttons["设置"].tap()
        let model = app.textFields["多模态模型名称"]
        model.tap()
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 4))
        // The section header is outside every input and control.
        app.staticTexts["餐照识别模型"].tap()
        let gone = XCTNSPredicateExpectation(predicate: NSPredicate(format: "exists == false"), object: app.keyboards.firstMatch)
        XCTAssertEqual(XCTWaiter.wait(for: [gone], timeout: 3), .completed)
        model.tap()
        XCTAssertTrue(app.keyboards.firstMatch.waitForExistence(timeout: 3))
    }
}
