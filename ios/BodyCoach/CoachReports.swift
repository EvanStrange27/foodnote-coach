import CryptoKit
import SwiftUI
import WebKit

enum CoachReportKind: String, Codable {
    case daily, nightly, weekly

    var title: String {
        switch self { case .daily: return "日报"; case .nightly: return "睡前报告"; case .weekly: return "周报" }
    }
}

struct CoachReport: Codable, Identifiable {
    let kind: CoachReportKind
    let day: String
    let version: String
    let updated: String
    let html: String
    var planAvailable: Bool? = nil

    var id: String { kind.rawValue + "/" + day }
    var updatedLabel: String { String(updated.prefix(16)).replacingOccurrences(of: "T", with: " ") }

    func validate() throws {
        _ = try Beijing.start(day)
        let hash = SHA256.hash(data: Data(html.utf8)).map { String(format: "%02x", $0) }.joined()
        guard hash == version, html.hasPrefix("<!doctype html>") else { throw AppIssue("报告内容校验失败。") }
    }
}

struct ReportPage: Decodable {
    let reports: [CoachReport]
    let more: Bool
}

@MainActor final class CoachReports: ObservableObject {
    @Published private(set) var items: [String: CoachReport] = [:]
    @Published private(set) var status = ""
    private var identity: String?
    private var active: Task<Void, Never>?
    private var retry: Task<Void, Never>?
    private var again = false

    init() {
        if let conn = try? Connection.current() { select(conn) }
    }

    private func filename(_ conn: Connection) -> String { "coach-html-" + conn.identity + ".json" }

    private func select(_ conn: Connection) {
        guard identity != conn.identity else { return }
        identity = conn.identity
        items = (try? Disk.load(filename(conn), as: [String: CoachReport].self)) ?? [:]
        status = ""
    }

    func schedule() {
        guard let conn = try? Connection.current() else { return }
        select(conn)
        CoachOutbox.shared.schedule()
        if active != nil { again = true; return }
        retry?.cancel()
        active = Task {
            defer { active = nil }
            repeat {
                again = false
                guard let current = try? Connection.current() else { return }
                select(current)
                await AppAlerts.shared.registerPush()
                async let replies: Void = checkReplies(current)
                do {
                    try await pull(current)
                    if identity == current.identity { status = "" }
                } catch {
                    if identity != current.identity { continue }
                    status = items.isEmpty ? "等待与配对电脑同步" : "当前显示已下载的报告"
                    retry = Task { [weak self] in
                        try? await Task.sleep(for: .seconds(60))
                        if !Task.isCancelled { self?.schedule() }
                    }
                }
                await replies
            } while again
        }
    }

    func backgroundRefresh() async {
        schedule()
        await active?.value
    }
    func cancelBackgroundRefresh() {
        if UIApplication.shared.applicationState == .background { again = false; active?.cancel() }
    }

    private func checkReplies(_ conn: Connection) async {
        guard let snapshot = try? await coachPost("chat", [:], as: ChatSnapshot.self, connection: conn),
              snapshot.online, identity == conn.identity else { return }
        await notify(snapshot, connection: conn)
    }

    fileprivate func notify(_ snapshot: ChatSnapshot, connection: Connection) async {
        guard snapshot.online, identity == connection.identity else { return }
        let cached = try? Disk.load("coach-conversation-" + connection.identity + ".json", as: ChatSnapshot.self)
        let recent = items.values.max { $0.updated < $1.updated }
        await AppAlerts.shared.coach(snapshot.messages.filter { $0.role == "coach" }.map { ($0.id, $0.text) },
                                     pair: connection.identity, cached: cached?.messages.filter { $0.role == "coach" }.map(\.id),
                                     reportID: recent?.id)
    }

    private func pull(_ conn: Connection) async throws {
        while identity == conn.identity {
            let known = items.mapValues(\.version)
            let request = try JSONEncoder().encode(["known": known])
            let data = try await conn.post("v1/reports", body: request, authenticated: true)
            guard identity == conn.identity else { return }
            let page = try JSONDecoder().decode(ReportPage.self, from: data)
            if page.reports.isEmpty && !page.more { return }
            var next = items
            for report in page.reports {
                try report.validate()
                next[report.id] = report
            }
            guard !page.more || next.mapValues(\.version) != known else { throw AppIssue("报告同步没有取得新版本。") }
            try Disk.save(next, filename(conn))
            items = next
            for report in page.reports where report.day == Beijing.day(Date()) ||
                (!known.isEmpty && known[report.id] == nil && report.day == Beijing.day(Beijing.add(-1, to: Date()))) {
                await AppAlerts.shared.report(report, pair: conn.identity, revision: known[report.id] != nil)
            }
            if !page.more { return }
        }
    }
}

private struct ReportWebView: UIViewRepresentable {
    let report: CoachReport
    let revealTitle: (Bool) -> Void

    final class Coordinator: NSObject, WKNavigationDelegate {
        var version = ""
        var observation: NSKeyValueObservation?
        var reveal: (Bool) -> Void
        private var anchor: CGFloat = 0
        private var visible = true

        init(_ reveal: @escaping (Bool) -> Void) { self.reveal = reveal }

        func scrollChanged(_ scroll: UIScrollView) {
            let bottom = max(0, scroll.contentSize.height - scroll.bounds.height + scroll.adjustedContentInset.bottom)
            let y = min(bottom, max(0, scroll.contentOffset.y + scroll.adjustedContentInset.top))
            var next = visible
            if y <= 4 {
                anchor = y
                next = true
            } else if scroll.isDragging || scroll.isDecelerating || scroll.isTracking {
                anchor = visible ? min(anchor, y) : max(anchor, y)
                if visible && y - anchor > 28 { next = false }
                if !visible && anchor - y > 14 { next = true }
            }
            guard next != visible else { return }
            visible = next
            anchor = y
            DispatchQueue.main.async { [weak self] in self?.reveal(next) }
        }

        func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction,
                     decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
            let url = navigationAction.request.url
            if navigationAction.navigationType == .linkActivated, let url, url.scheme == "https" {
                decisionHandler(.cancel)
                UIApplication.shared.open(url)
            } else {
                decisionHandler((url == nil || url?.scheme == "about") ? .allow : .cancel)
            }
        }
    }
    func makeCoordinator() -> Coordinator { Coordinator(revealTitle) }
    func makeUIView(context: Context) -> WKWebView {
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .nonPersistent()
        configuration.defaultWebpagePreferences.allowsContentJavaScript = false
        let view = WKWebView(frame: .zero, configuration: configuration)
        let coordinator = context.coordinator
        view.navigationDelegate = coordinator
        view.allowsLinkPreview = false
        view.scrollView.contentInsetAdjustmentBehavior = .never
        coordinator.observation = view.scrollView.observe(\.contentOffset, options: .new) { [weak coordinator] scroll, _ in
            coordinator?.scrollChanged(scroll)
        }
        return view
    }
    func updateUIView(_ view: WKWebView, context: Context) {
        context.coordinator.reveal = revealTitle
        guard context.coordinator.version != report.version else { return }
        context.coordinator.version = report.version
        let insets = """
        <style>@media screen{body{font-family:'PingFang SC','Microsoft YaHei',sans-serif}main{padding-top:0}.dateline{display:none}header{padding-top:calc(env(safe-area-inset-top,0px) + 64px)}
        footer{padding-bottom:calc(env(safe-area-inset-bottom,0px) + 64px)}
        @media(orientation:landscape){main{padding-left:max(14px,env(safe-area-inset-left));padding-right:max(14px,env(safe-area-inset-right))}}}</style>
        """
        let html = report.html.replacingOccurrences(of:"width=device-width,initial-scale=1", with:"width=device-width,initial-scale=1,viewport-fit=cover")
            .replacingOccurrences(of:"</head>", with:insets + "</head>")
        view.loadHTMLString(html, baseURL: nil)
    }
    static func dismantleUIView(_ view: WKWebView, coordinator: Coordinator) {
        coordinator.observation = nil
    }
}

private func coachPost<T: Decodable>(_ path: String, _ body: [String:Any], as type: T.Type, connection: Connection? = nil) async throws -> T {
    guard let conn = try connection ?? Connection.current(), try Connection.current()?.identity == conn.identity else {
        throw AppIssue("请核对已配对的电脑。")
    }
    let data = try await conn.post("v1/coach/" + path, body: JSONSerialization.data(withJSONObject: body), authenticated: true)
    guard try Connection.current()?.identity == conn.identity else { throw AppIssue("配对已变更，请重新打开报告。") }
    return try JSONDecoder().decode(type, from: data)
}

private struct TemplatePreview: Decodable {
    struct Move: Decodable {
        struct Warmup: Decodable { let weight: Double; let reps: Int }
        let name: String, weight: Double, unit: String, sets: Int, reps: Int, rest: Int
        let upper: Int?, floor: Int?, increment: Double?, warmup: [Warmup]?, assistance: Bool?
        var load: String { unit == "自重" ? unit : (assistance == true ? "辅助 " : "") + weight.formatted() + " " + unit }
    }
    struct Summary: Decodable {
        let day: String, name: String, operation: String, moves: [Move]
        let previous_summary: [String]?
    }
    let id: String, state: String, summary: Summary
    struct Receipt: Decodable {
        let verified: Bool?, version: Int?, differences: [String]?, repair_id: String?
    }
    let receipt: Receipt?
}

private struct PlanConfirmation: View {
    let report: CoachReport
    @Environment(\.dismiss) var dismiss
    @State private var draft: TemplatePreview?
    @State private var error = ""
    @State private var busy = false

    func load(_ commit: Bool, repairID: String? = nil) async {
        busy = true
        defer { busy = false }
        do {
            if commit, let draft {
                self.draft = try await coachPost("confirm", ["id":repairID ?? draft.id, "confirmed":true, "detailed_receipt":true], as: TemplatePreview.self)
            } else {
                draft = try await coachPost("plan", ["day":report.day, "detailed_receipt":true], as: TemplatePreview.self)
            }
            error = ""
        } catch { self.error = error.localizedDescription }
    }
    var body: some View {
        NavigationStack {
            List {
                if let draft {
                    Section { LabeledContent(draft.summary.name, value: draft.summary.day) } header: { Text(draft.summary.operation + "训记模版") }
                    ForEach(draft.summary.moves, id: \.name) { m in
                        VStack(alignment: .leading, spacing: 4) {
                            Text(m.name).font(.headline)
                            Text("\(m.load) · \(m.sets) 组 × \(m.reps) 次 · 休 \(m.rest) 秒")
                            ForEach(Array((m.warmup ?? []).enumerated()), id: \.offset) { _, s in
                                Text("热身  \(s.weight.formatted()) \(m.unit) × \(s.reps) 次").font(.caption)
                            }
                            if let upper = m.upper, let step = m.increment, step > 0, m.assistance != true {
                                Text("各组达到 \(upper) 次后加 \(step.formatted()) \(m.unit)，回到 \(m.floor ?? m.reps) 次。").font(.caption)
                            }
                        }
                    }
                    if let prior = draft.summary.previous_summary, !prior.isEmpty {
                        DisclosureGroup("训记当前版本") {
                            ForEach(Array(prior.enumerated()), id: \.offset) { _, line in Text(line) }
                        }
                    }
                    if draft.state == "done" {
                        Label("训记已回读确认，可从 Agent 模版开练。", systemImage: "checkmark.circle.fill")
                    } else if draft.state == "sending" || draft.state == "accepted" {
                        if let differences = draft.receipt?.differences, !differences.isEmpty {
                            Section("与训记回读的差异") {
                                ForEach(Array(differences.enumerated()), id: \.offset) { _, line in Text(line) }
                                if let id = draft.receipt?.repair_id {
                                    Button("确认按以上预览修正组类型与休息") { Task { await load(true, repairID: id) } }
                                        .disabled(busy)
                                }
                            }
                        }
                        Button("重新读取训记模版") { Task { await load(false) } }.disabled(busy)
                    } else if error.isEmpty {
                        Button("确认导入训记") { Task { await load(true) } }.disabled(busy)
                    }
                }
                if busy { ProgressView() }
                if !error.isEmpty { Text(error); Button("重新核对") { Task { await load(false) } } }
            }
            .navigationTitle("核对模版").navigationBarTitleDisplayMode(.inline)
            .toolbar { Button("完成") { dismiss() } }
            .task { await load(false) }
        }
    }
}

private struct ChatSnapshot: Codable {
    struct Message: Codable, Identifiable {
        let id: String, role: String, text: String
        let html: String?, requestID: String?
    }
    struct Request: Codable, Identifiable {
        let id: String
        var state: String
        var error: String? = nil, stage: String? = nil, day: String? = nil, kind: String? = nil
        var text: String? = nil, feedback: Bool? = nil, created: Double? = nil
    }
    let online: Bool
    var messages: [Message], requests: [Request]

    mutating func apply(_ change: FailureChange) {
        switch change.action {
        case .delete:
            requests.removeAll { $0.id == change.messageID }
            messages.removeAll { $0.requestID == change.messageID }
        case .ignore, .restore:
            if let i = requests.firstIndex(where: { $0.id == change.messageID && ["ignored","error"].contains($0.state) }) {
                requests[i].state = change.action == .ignore ? "ignored" : "error"
            }
        }
    }
}

private enum FailureAction: String, Codable { case ignore, restore, delete }

private struct FailureChange: Codable {
    let operationID: String
    let messageID: String
    let action: FailureAction
    var payload: [String:Any] {
        ["id":messageID, "operation_id":operationID, "action":action.rawValue, "confirmed":action == .delete]
    }
}

private struct OutgoingMessage: Codable, Identifiable {
    let id: String, text: String, day: String, kind: String, feedback: Bool
    let retryID: String?
    var payload: [String:Any] {
        var fields: [String:Any] = ["id": id, "text": text, "day": day, "kind": kind, "feedback": feedback]
        if let retryID { fields["retry"] = true; fields["retry_id"] = retryID }
        return fields
    }
}

@MainActor private final class CoachOutbox: ObservableObject {
    static let shared = CoachOutbox()
    @Published private(set) var items: [OutgoingMessage] = []
    @Published private(set) var changes: [FailureChange] = []
    @Published private(set) var failureRevision = 0
    @Published private(set) var status = ""
    private var identity: String?, task: Task<Void, Never>?, retry: Task<Void, Never>?

    private func select(_ conn: Connection) throws {
        if identity != conn.identity {
            let pending = try Disk.load("coach-outbox-" + conn.identity + ".json", as: [OutgoingMessage].self) ?? []
            let actions = try Disk.load("coach-failure-actions-" + conn.identity + ".json", as: [FailureChange].self) ?? []
            identity = conn.identity
            items = pending
            changes = actions
            status = ""
        }
    }
    private func save(_ pending: [OutgoingMessage], _ conn: Connection) throws {
        try Disk.save(pending, "coach-outbox-" + conn.identity + ".json")
        items = pending
    }
    private func saveChanges(_ value: [FailureChange], _ conn: Connection) throws {
        try Disk.save(value, "coach-failure-actions-" + conn.identity + ".json")
        changes = value
    }
    func put(_ change: FailureChange) throws {
        guard let conn = try Connection.current() else { throw AppIssue("请先配对电脑。") }
        try select(conn)
        try saveChanges(changes + [change], conn)
        schedule()
    }
    func put(_ message: OutgoingMessage) throws {
        guard let conn = try Connection.current() else { throw AppIssue("请先配对电脑。") }
        try select(conn)
        if !items.contains(where: { $0.id == message.id }) { try save(items + [message], conn) }
        schedule()
    }
    func schedule() {
        guard let conn = try? Connection.current() else { return }
        do { try select(conn) } catch { status = error.localizedDescription; return }
        guard task == nil, !items.isEmpty || !changes.isEmpty else { return }
        retry?.cancel()
        task = Task {
            defer { task = nil }
            do {
                while identity == conn.identity {
                    if let change = changes.first {
                        let ack = try await coachPost("failure-action", change.payload, as: ChatSnapshot.Request.self, connection: conn)
                        guard identity == conn.identity, try Connection.current()?.identity == conn.identity else { return }
                        guard ack.id == change.messageID else { throw AppIssue("留言操作回执不匹配。") }
                        try saveChanges(Array(changes.dropFirst()), conn)
                        failureRevision += 1
                    } else if let first = items.first {
                        let ack = try await coachPost("message", first.payload, as: ChatSnapshot.Request.self, connection: conn)
                        guard identity == conn.identity, try Connection.current()?.identity == conn.identity else { return }
                        guard ack.id == first.id else { throw AppIssue("消息回执不匹配。") }
                        try save(items.filter { $0.id != first.id }, conn)
                    } else {
                        break
                    }
                    status = ""
                }
            } catch {
                status = changes.isEmpty ? "原消息已保存在手机，等待连接电脑。" : "留言操作已保存在手机，等待同步。"
                retry = Task { [weak self] in
                    try? await Task.sleep(for: .seconds(20))
                    if !Task.isCancelled { self?.schedule() }
                }
            }
        }
    }
}

private func chatEscape(_ s: String) -> String {
    s.replacingOccurrences(of: "&", with: "&amp;").replacingOccurrences(of: "<", with: "&lt;")
     .replacingOccurrences(of: ">", with: "&gt;").replacingOccurrences(of: "\"", with: "&quot;")
}

private struct ChatTranscript: UIViewRepresentable {
    let bodyHTML: String, onLink: (URL) -> Void
    final class Coordinator: NSObject, WKNavigationDelegate {
        var html: String?, link: (URL) -> Void
        var navigation: WKNavigation?
        private var readingOffset: CGFloat?
        private var observations: [NSKeyValueObservation] = []
        private var alignmentScheduled = false

        init(_ link: @escaping (URL) -> Void) { self.link = link }

        private func bottom(of scroll: UIScrollView) -> CGFloat {
            max(-scroll.adjustedContentInset.top,
                scroll.contentSize.height - scroll.bounds.height + scroll.adjustedContentInset.bottom)
        }

        func observe(_ scroll: UIScrollView) {
            observations = [
                scroll.observe(\.contentSize, options: .new) { [weak self] scroll, _ in
                    self?.alignAfterLayout(scroll)
                },
                scroll.observe(\.bounds, options: [.old, .new]) { [weak self] scroll, change in
                    if change.oldValue?.size != change.newValue?.size { self?.alignAfterLayout(scroll) }
                },
                scroll.observe(\.contentOffset, options: .new) { [weak self] scroll, _ in
                    guard let self, scroll.isDragging || scroll.isDecelerating else { return }
                    self.readingOffset = self.bottom(of: scroll) - scroll.contentOffset.y < 48
                        ? nil : scroll.contentOffset.y
                }
            ]
        }

        private func alignAfterLayout(_ scroll: UIScrollView) {
            guard !alignmentScheduled else { return }
            alignmentScheduled = true
            DispatchQueue.main.async { [weak self, weak scroll] in
                guard let self else { return }
                self.alignmentScheduled = false
                guard let scroll, scroll.bounds.height > 0, scroll.contentSize.height > 0,
                      !scroll.isTracking, !scroll.isDragging, !scroll.isDecelerating else { return }
                let bottom = self.bottom(of: scroll)
                let y = min(bottom, max(-scroll.adjustedContentInset.top, self.readingOffset ?? bottom))
                if abs(y - scroll.contentOffset.y) > 0.5 {
                    scroll.setContentOffset(CGPoint(x: scroll.contentOffset.x, y: y), animated: false)
                }
            }
        }

        func webView(_ view: WKWebView, decidePolicyFor action: WKNavigationAction,
                     decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
            if action.navigationType == .linkActivated, let url = action.request.url {
                decisionHandler(.cancel)
                link(url)
            } else {
                decisionHandler(action.request.url?.scheme == "about" || action.request.url == nil ? .allow : .cancel)
            }
        }
        func webView(_ view: WKWebView, didFinish navigation: WKNavigation!) {
            guard navigation === self.navigation else { return }
            alignAfterLayout(view.scrollView)
        }
    }
    func makeCoordinator() -> Coordinator { Coordinator(onLink) }
    func makeUIView(context: Context) -> WKWebView {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        config.defaultWebpagePreferences.allowsContentJavaScript = false
        let view = WKWebView(frame: .zero, configuration: config)
        view.navigationDelegate = context.coordinator
        context.coordinator.observe(view.scrollView)
        view.allowsLinkPreview = false
        return view
    }
    func updateUIView(_ view: WKWebView, context: Context) {
        let c = context.coordinator
        c.link = onLink
        guard c.html != bodyHTML, c.html != nil || !bodyHTML.isEmpty else { return }
        c.html = bodyHTML
        let head = """
        <!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
        <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'">
        <style>:root{color-scheme:light dark}*{box-sizing:border-box}body{font:-apple-system-body;font-family:'PingFang SC','Microsoft YaHei',sans-serif;line-height:1.58;margin:0;padding:0 16px 12px;overflow-wrap:anywhere}article{padding:14px 0;border-bottom:1px solid #8885}small{color:#717171;font-size:.82em}p,ul,ol,pre,table{margin:.48em 0}h1,h2,h3{font-size:1.15em}p:last-child{margin-bottom:0}a{color:inherit;text-underline-offset:3px}blockquote{margin:.4em 0;padding-left:.8em;border-left:2px solid #888}pre,table{display:block;max-width:100%;overflow-x:auto}td,th{padding:4px 8px;border:1px solid #8886}table{border-collapse:collapse}.raw{white-space:pre-wrap}.retry{display:inline-block;padding:6px 0;font-weight:650}@media(prefers-color-scheme:dark){small{color:#aaa}}</style><body>
        """
        c.navigation = view.loadHTMLString(head + bodyHTML + "</body></html>", baseURL: nil)
    }
}

private struct ReportChat: View {
    let day: String
    let kind: CoachReportKind
    var onClose: (() -> Void)?
    @State private var feedback: Bool
    init(day: String, kind: CoachReportKind, onClose: (() -> Void)? = nil) {
        self.day = day
        self.kind = kind
        self.onClose = onClose
        _feedback = State(initialValue: kind == .nightly)
    }
    @Environment(\.dismiss) var dismiss
    @EnvironmentObject var reports: CoachReports
    @ObservedObject private var outbox = CoachOutbox.shared
    @State private var snapshot: ChatSnapshot?
    @State private var text = ""
    @State private var error = ""
    @State private var identity = ""
    @State private var path: [String] = []
    @State private var connected = false
    @State private var showIgnored = false
    @State private var deleting: ChatSnapshot.Request?

    func refresh() async {
        do {
            guard let conn = try Connection.current() else { throw AppIssue("请先配对电脑。") }
            if identity != conn.identity {
                identity = conn.identity
                snapshot = try? Disk.load("coach-conversation-" + identity + ".json", as: ChatSnapshot.self)
                for change in outbox.changes { snapshot?.apply(change) }
            }
            let revision = outbox.failureRevision
            var next = try await coachPost("chat", [:], as: ChatSnapshot.self, connection: conn)
            guard revision == outbox.failureRevision else { return }
            for change in outbox.changes { next.apply(change) }
            let prior = Set((snapshot?.requests ?? []).filter { $0.state == "done" }.map(\.id))
            if next.requests.contains(where: { $0.state == "done" && !prior.contains($0.id) }) { reports.schedule() }
            guard identity == conn.identity else { return }
            await reports.notify(next, connection: conn)
            guard identity == conn.identity, revision == outbox.failureRevision,
                  try Connection.current()?.identity == conn.identity else { return }
            try Disk.save(next, "coach-conversation-" + identity + ".json")
            snapshot = next
            connected = true
            error = ""
        } catch {
            connected = false
            self.error = error.localizedDescription
        }
    }
    private var transcript: String {
        var fragments: [String] = []
        let hidden = Set((snapshot?.requests ?? []).filter { $0.state == "ignored" }.map(\.id))
        let messages = (snapshot?.messages ?? []).filter { !hidden.contains($0.requestID ?? "") }
        let represented = Set(messages.compactMap(\.requestID))
        for m in messages {
            let body = m.role == "coach" ? m.html : nil
            fragments.append("<article><small>" + (m.role == "user" ? "我" : "教练") + "</small>"
                + (body ?? "<p class='raw'>" + chatEscape(m.text) + "</p>") + "</article>")
        }
        let pending = Set(outbox.items.map(\.id))
        for r in snapshot?.requests ?? [] where !pending.contains(r.id) {
            if r.state == "done" || (r.state == "ignored" && !showIgnored) { continue }
            let line = represented.contains(r.id) ? "" : "<p class='raw'>" + chatEscape(r.text ?? "") + "</p>"
            let state = r.state == "ignored" ? "已忽略" : (r.state == "error" ? (r.error ?? "发送失败") : (r.stage ?? "电脑已收到"))
            var controls = ""
            if ["error","ignored"].contains(r.state), UUID(uuidString:r.id) != nil {
                let actions = r.state == "error" ? [("retry","重发原消息"),("ignore","忽略"),("delete","删除")] : [("restore","恢复留言"),("delete","删除")]
                controls = "<br>" + actions.map { "<a class='retry' href='bodycoach-" + $0.0 + "://" + r.id + "'>" + $0.1 + "</a>" }.joined(separator:"　")
            }
            fragments.append("<article><small>我 · " + chatEscape(r.day ?? "") + "</small>" + line + "<small>" + chatEscape(state) + "</small>" + controls + "</article>")
        }
        for r in outbox.items {
            fragments.append("<article><small>我 · 手机待发送</small><p class='raw'>" + chatEscape(r.text) + "</p></article>")
        }
        return fragments.joined()
    }
    private var ignoredCount: Int { snapshot?.requests.filter { $0.state == "ignored" }.count ?? 0 }
    private func manage(_ action: FailureAction, _ message: ChatSnapshot.Request) {
        do {
            guard let conn = try Connection.current(), identity == conn.identity else { throw AppIssue("请核对配对电脑。") }
            let change = FailureChange(operationID: UUID().uuidString.lowercased(), messageID: message.id, action: action)
            try outbox.put(change)
            snapshot?.apply(change)
            if let snapshot { try Disk.save(snapshot, "coach-conversation-" + identity + ".json") }
            if ignoredCount == 0 { showIgnored = false }
            error = ""
        } catch { self.error = error.localizedDescription }
    }
    private func link(_ url: URL) {
        if url.scheme == "https" { UIApplication.shared.open(url); return }
        if url.scheme == "bodycoach-report", let kind = url.host, CoachReportKind(rawValue: kind) != nil,
           url.path.count == 11, (try? Beijing.start(String(url.path.dropFirst()))) != nil {
            let key = kind + url.path
            path.append(key)
            if reports.items[key] == nil { reports.schedule() }
        } else if let scheme = url.scheme, let action = FailureAction(rawValue:String(scheme.dropFirst("bodycoach-".count))),
                  scheme.hasPrefix("bodycoach-"), let id = url.host?.lowercased(),
                  let item = snapshot?.requests.first(where: { $0.id == id && ["error","ignored"].contains($0.state) }) {
            if action == .delete { deleting = item }
            else { manage(action, item) }
        } else if url.scheme == "bodycoach-retry", let id = url.host?.lowercased(),
                  let r = snapshot?.requests.first(where: { $0.id == id && $0.state == "error" }),
                  let body = r.text, let day = r.day, let kind = r.kind {
            do {
                try outbox.put(OutgoingMessage(id:id,text:body,day:day,kind:kind,feedback:r.feedback ?? false,retryID:UUID().uuidString))
            } catch { self.error = error.localizedDescription }
        }
    }
    private func send() {
        let body = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !body.isEmpty else { return }
        guard body.count <= 4000 else { error = "每条消息最多 4,000 字。"; return }
        do {
            try outbox.put(OutgoingMessage(id:UUID().uuidString.lowercased(), text:body, day:day,
                kind:kind.rawValue, feedback:feedback, retryID:nil))
            text = ""
            error = ""
        } catch { self.error = error.localizedDescription }
    }
    var body: some View {
        NavigationStack(path: $path) {
            VStack(spacing: 0) {
                Label(connected ? (snapshot?.online == true ? "配对电脑在线 · 日报教练会话" : "电脑已连接 · 等待教练") : "等待配对电脑",
                      systemImage: connected ? "desktopcomputer" : "wifi.slash")
                    .font(.caption).frame(maxWidth: .infinity, alignment: .leading).padding()
                if ignoredCount > 0 {
                    Button(showIgnored ? "收起已忽略留言" : "已忽略（\(ignoredCount)）") { showIgnored.toggle() }
                        .font(.footnote).frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal)
                }
                ChatTranscript(bodyHTML: transcript, onLink: link)
                if !error.isEmpty || !outbox.status.isEmpty {
                    Text(outbox.status.isEmpty ? error : outbox.status).font(.caption).foregroundStyle(.secondary)
                }
                HStack {
                    if kind != .weekly {
                        Menu {
                            Picker("消息类型", selection: $feedback) {
                                Text("报告追问").tag(false)
                                Text("训练反馈").tag(true)
                            }
                        } label: {
                            Image(systemName:feedback ? "figure.strengthtraining.traditional" : "bubble.left")
                                .frame(minWidth:36,minHeight:44)
                        }.accessibilityLabel("消息类型").accessibilityValue(feedback ? "训练反馈" : "报告追问")
                    }
                    TextField(feedback ? "今天练得怎么样？" : "关于这份报告…", text: $text, axis: .vertical)
                        .lineLimit(1...4).textFieldStyle(.roundedBorder)
                    Button("发送", action: send).disabled(text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }.padding()
            }.navigationTitle("教练对话").navigationBarTitleDisplayMode(.inline)
            .toolbar {
                Button("完成") {
                    if let onClose { onClose() } else { dismiss() }
                }
            }
            .alert("删除这条失败留言？", isPresented: Binding(get: { deleting != nil }, set: { if !$0 { deleting = nil } }), presenting: deleting) { item in
                Button("删除留言", role: .destructive) { manage(.delete, item) }
                Button("取消", role: .cancel) {}
            } message: { item in
                Text((item.text ?? "") + "\n\n删除后无法恢复。")
            }
            .onChange(of: outbox.failureRevision) { _, _ in Task { await refresh() } }
            .navigationDestination(for: String.self) { key in
                if let article = reports.items[key] { ArticleScreen(report: article) }
                else { ContentUnavailableView("等待报告同步", systemImage:"arrow.clockwise") }
            }
            .task {
                outbox.schedule()
                while !Task.isCancelled { await refresh(); try? await Task.sleep(for: .seconds(5)) }
            }
        }.tint(.primary)
    }
}

private enum ReportAction: String, Identifiable { case chat, confirm; var id: String { rawValue } }

private extension View {
    @ViewBuilder func reportGlass<S: Shape>(in shape: S, interactive: Bool = true) -> some View {
        if #available(iOS 26.0, *) {
            self.glassEffect(interactive ? .regular.interactive() : .regular, in: shape)
        } else {
            self.background(.regularMaterial, in: shape)
                .overlay(shape.stroke(.primary.opacity(0.13), lineWidth: 0.5))
                .shadow(color: .black.opacity(0.12), radius: 5, y: 2)
        }
    }
}

private struct ArticleScreen: View {
    let report: CoachReport
    var onClose: (() -> Void)? = nil
    @Environment(\.dismiss) private var dismiss
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var action: ReportAction?
    @State private var titleVisible = true

    private var canConfirm: Bool {
        report.kind == .daily && report.planAvailable == true && report.day == Beijing.day(Date())
            && Beijing.calendar.component(.hour, from: Date()) >= 9
    }
    var body: some View {
        ZStack {
            ReportWebView(report:report) { show in
                withAnimation(reduceMotion ? nil : .easeOut(duration:0.19)) { titleVisible = show }
            }.ignoresSafeArea(.container)
        }
        .overlay(alignment:.topLeading) {
            Button {
                if let onClose { onClose() } else { dismiss() }
            } label: {
                Image(systemName:"chevron.backward").font(.headline)
                    .frame(width:46,height:46).contentShape(Circle()).reportGlass(in:Circle())
            }.buttonStyle(.plain).accessibilityLabel("返回").accessibilityIdentifier("report-back-" + report.id)
                .padding(.leading,14).padding(.top,5)
        }
        .overlay(alignment:.top) {
            if titleVisible {
                Text(report.day + " " + report.kind.title)
                    .font(.subheadline.weight(.semibold)).lineLimit(1).minimumScaleFactor(0.8)
                    .padding(.horizontal,14).frame(minHeight:36)
                    .reportGlass(in:Capsule(),interactive:false).padding(.horizontal,67).padding(.top,10)
                    .allowsHitTesting(false).accessibilityAddTraits(.isHeader)
                    .accessibilityIdentifier("report-title-" + report.id)
                    .transition(.opacity)
            }
        }
        .overlay(alignment:.bottomTrailing) {
            Button { action = .chat } label: {
                Label("问教练",systemImage:"bubble.left.and.bubble.right")
                    .font(.subheadline.weight(.semibold)).padding(.horizontal,15).frame(minHeight:46)
                    .contentShape(Capsule()).reportGlass(in:Capsule())
            }.buttonStyle(.plain).accessibilityIdentifier("report-coach")
                .padding(.trailing,15).padding(.bottom,8)
        }
        .overlay(alignment:.bottomLeading) {
            if canConfirm {
                Button { action = .confirm } label: {
                    Label("核对训记模版",systemImage:"checklist")
                        .font(.subheadline.weight(.semibold)).padding(.horizontal,14).frame(minHeight:46)
                        .contentShape(Capsule()).reportGlass(in:Capsule())
                }.buttonStyle(.plain).padding(.leading,15).padding(.bottom,8)
            }
        }
        .toolbar(.hidden, for:.navigationBar,.tabBar)
        .sheet(item:$action) { item in
            if item == .confirm { PlanConfirmation(report:report) }
            else { ReportChat(day: report.day, kind: report.kind) }
        }
    }
}

enum ReportNotification: Identifiable {
    case article(String)
    case conversation(day: String, kind: CoachReportKind)

    nonisolated var id: String {
        switch self {
        case .article(let id): return id
        case .conversation(let day, let kind): return "coach/" + kind.rawValue + "/" + day
        }
    }
}

struct ReportNotificationScreen: View {
    let destination: ReportNotification
    let onClose: () -> Void
    @EnvironmentObject private var reports: CoachReports

    var body: some View {
        switch destination {
        case .article(let id):
            if let report = reports.items[id] {
                ArticleScreen(report: report, onClose: onClose)
            } else {
                NavigationStack {
                    ContentUnavailableView("等待报告同步", systemImage: "arrow.clockwise",
                                           description: Text("同步后会自动显示这篇报告。"))
                        .navigationTitle("教练报告")
                        .toolbar {
                            ToolbarItem(placement: .cancellationAction) { Button("返回", action: onClose) }
                        }
                }
            }
        case .conversation(let day, let kind):
            ReportChat(day: day, kind: kind, onClose: onClose)
        }
    }
}

struct CoachReportsView: View {
    @EnvironmentObject private var reports: CoachReports
    private var history: [CoachReport] {
        let rank: [CoachReportKind:Int] = [.nightly:0,.daily:1,.weekly:2]
        return reports.items.values.sorted { a,b in
            a.day == b.day ? rank[a.kind, default:0] < rank[b.kind, default:0] : a.day > b.day
        }
    }
    var body: some View {
        NavigationStack {
            List {
                if let first = history.first {
                    Section(first.day) {
                        ForEach(history.filter { $0.day == first.day }) { r in reportLink(r) }
                    }
                    let prior = history.filter { $0.day != first.day }
                    if !prior.isEmpty {
                        Section("历史报告") { ForEach(prior) { reportLink($0) } }
                    }
                } else {
                    ContentUnavailableView("尚无报告", systemImage: "doc.text",
                       description: Text("连接配对电脑所在的无线网络即可同步。"))
                }
                if !reports.status.isEmpty { Text(reports.status).font(.footnote).foregroundStyle(.secondary) }
            }
            .navigationTitle("教练报告")
            .navigationDestination(for: ReportRoute.self) { route in
                if let r = reports.items[route.id] { ArticleScreen(report: r) }
            }
            .toolbar { Button("同步", systemImage:"arrow.clockwise") { reports.schedule() } }
            .onAppear { reports.schedule() }
        }.tint(.primary)
    }
    private func reportLink(_ r: CoachReport) -> some View {
        NavigationLink(value: ReportRoute(id: r.id)) {
            LabeledContent(r.kind.title, value:r.day)
        }
    }
}
