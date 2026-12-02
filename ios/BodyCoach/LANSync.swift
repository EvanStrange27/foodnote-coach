import Foundation
import CryptoKit
import Security
import HealthKit
import Network

struct PairCode: Codable {
    let version: Int, url: URL, pin: String, code: String

    static func isTailscaleAddress(_ ip: [UInt8]) -> Bool {
        ip.count == 4 && ip[0] == 100 && (64...127).contains(ip[1])
    }

    func validate() throws {
        guard version == 1, url.scheme == "https", let host = url.host,
              url.port.map({ (1...65535).contains($0) }) == true,
              url.user == nil, url.password == nil, url.fragment == nil, url.query == nil,
              url.path.isEmpty || url.path == "/", pin.range(of: #"^[0-9a-f]{64}$"#, options: .regularExpression) != nil,
              code.range(of: #"^[A-Za-z0-9_-]{32,64}$"#, options: .regularExpression) != nil else { throw AppIssue("请选择电脑接收端生成的配对码。") }
        let parts = host.components(separatedBy: ".")
        let ip = parts.compactMap(UInt8.init)
        guard ip.count == 4, parts == ip.map({ String($0) }),
              ip[0] == 10 || (ip[0] == 192 && ip[1] == 168) || (ip[0] == 172 && (16...31).contains(ip[1]))
                  || (ip[0] == 169 && ip[1] == 254) || Self.isTailscaleAddress(ip) else {
            throw AppIssue("配对地址须为局域网或 Tailscale IPv4。")
        }
    }
}
struct Connection: Codable {
    let url: URL, pin: String, token: String
    var identity: String { SHA256.hash(data: Data(token.utf8)).map { String(format: "%02x", $0) }.joined() }
    static func current() throws -> Self? {
        try Vault.read("lan").map { try JSONDecoder().decode(Self.self, from: $0) }
    }
    func post(_ path: String, body: Data, authenticated: Bool) async throws -> Data {
        let host = url.host!
        let delegate = Pinned(host: host, pin: pin)
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 12
        config.timeoutIntervalForResource = 20
        config.waitsForConnectivity = false
        config.allowsCellularAccess = PairCode.isTailscaleAddress(host.components(separatedBy: ".").compactMap(UInt8.init))
        config.connectionProxyDictionary = [:]
        let session = URLSession(configuration: config, delegate: delegate, delegateQueue: nil)
        defer { session.finishTasksAndInvalidate() }
        var req = URLRequest(url: url.appendingPathComponent(path))
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        if authenticated { req.setValue("Bearer " + token, forHTTPHeaderField: "Authorization") }
        req.httpBody = body
        let (data, response) = try await session.data(for: req)
        guard let http = response as? HTTPURLResponse, http.statusCode == 200 else {
            if (response as? HTTPURLResponse)?.statusCode == 401 { throw AppIssue("电脑未接受配对凭据，请重新扫码。") }
            if let reply = try? JSONDecoder().decode([String:String].self, from: data), let message = reply["error"] {
                throw AppIssue(message)
            }
            throw AppIssue("电脑尚未确认这批数据。")
        }
        return data
    }
    static func pair(_ text: String) async throws -> Self {
        let packet = try JSONDecoder().decode(PairCode.self, from: Data(text.utf8))
        try packet.validate()
        struct Attempt: Codable { let code: String, conn: Connection }
        let old = try Vault.read("pendingPair").map { try JSONDecoder().decode(Attempt.self, from: $0) }
        let conn: Connection
        if let old, old.code == packet.code, old.conn.url == packet.url, old.conn.pin == packet.pin {
            conn = old.conn
        } else {
            var bytes = [UInt8](repeating: 0, count: 32)
            guard SecRandomCopyBytes(kSecRandomDefault, 32, &bytes) == errSecSuccess else { throw AppIssue("设备密钥生成失败。") }
            conn = Connection(url: packet.url, pin: packet.pin, token: bytes.map { String(format: "%02x", $0) }.joined())
            try Vault.save(JSONEncoder().encode(Attempt(code: packet.code, conn: conn)), "pendingPair")
        }
        let body = try JSONSerialization.data(withJSONObject: ["code": packet.code, "deviceToken": conn.token])
        let data = try await conn.post("v1/pair", body: body, authenticated: false)
        guard (try JSONSerialization.jsonObject(with: data) as? [String: Bool])?["paired"] == true else { throw AppIssue("配对回执无效。") }
        try Vault.save(JSONEncoder().encode(conn), "lan")
        return conn
    }
}
private final class Pinned: NoRedirect, @unchecked Sendable {
    let host: String, pin: String
    init(host: String, pin: String) { self.host = host; self.pin = pin }
    func urlSession(_ session: URLSession, didReceive challenge: URLAuthenticationChallenge,
                    completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void) {
        let space = challenge.protectionSpace
        guard space.host == host, space.authenticationMethod == NSURLAuthenticationMethodServerTrust,
              let trust = space.serverTrust, let chain = SecTrustCopyCertificateChain(trust) as? [SecCertificate],
              let leaf = chain.first else { completionHandler(.cancelAuthenticationChallenge, nil); return }
        let certificate = SecCertificateCopyData(leaf) as Data
        let fingerprint = SHA256.hash(data: certificate).map { String(format: "%02x", $0) }.joined()
        guard fingerprint == pin, SecTrustSetAnchorCertificates(trust, [leaf] as CFArray) == errSecSuccess,
              SecTrustSetAnchorCertificatesOnly(trust, true) == errSecSuccess,
              SecTrustEvaluateWithError(trust, nil) else { completionHandler(.cancelAuthenticationChallenge, nil); return }
        completionHandler(.useCredential, URLCredential(trust: trust))
    }
}

private struct Batch: Codable {
    let revision: Int
    let timezone = "Asia/Shanghai"
    let days: [HealthDay]
    enum CodingKeys: String, CodingKey { case revision, timezone, days }
}
private struct WorkoutBatch: Codable {
    let revision: Int
    let workouts: [WorkoutSummary]
    let deleted: [UUID]
}

private struct SyncJournal: Codable {
    let identity: String
    var first: String, lastDiscovery: String
    var anchors: [String: Data] = [:]
    var dirty: Set<String> = []
    var revision = 0
    var outbox: Batch?
    var lastAck: Date?
    var workoutAnchor: Data?
    var workoutRevision: Int?
    var workoutBatch: WorkoutBatch?
    init(identity: String) {
        self.identity = identity
        let today = Date()
        let start = Beijing.add(-27, to: Beijing.calendar.startOfDay(for: today))
        first = Beijing.day(start)
        lastDiscovery = Beijing.day(today)
        dirty = Beijing.range(start, today)
    }
}

@MainActor final class SyncEngine: ObservableObject {
    let reader = HealthReader()
    let labels = LabelLibrary()
    let reports = CoachReports()
    @Published var labelStatus = ""
    private var labelTask: Task<Void, Never>?
    private var labelRetry: Task<Void, Never>?
    private var labelsAgain = false
    @Published var status = "等待配对"
    @Published var host: String?
    private var active: Task<Void, Never>?
    private var retry: Task<Void, Never>?
    private var retrySeconds: UInt64 = 30
    private var acknowledgements: [() -> Void] = []
    private var again = false
    private var explicitlyRequested = Set<String>()
    private var lastForeground: Date?
    private let monitor = NWPathMonitor()
    private let file = "health-sync.json"

    init() {
        labels.changed = { [weak self] in self?.scheduleLabels() }
        host = (try? Connection.current())?.url.host
        monitor.pathUpdateHandler = { [weak self] path in
            if path.status == .satisfied { Task { @MainActor in self?.schedule() } }
        }
        monitor.start(queue: DispatchQueue(label: "BodyCoach.lan-path"))
        watch()
    }
    func watch() {
        reader.observe { [weak self] completion in
            Task { @MainActor in
                guard let self, self.host != nil else { completion(); return }
                self.acknowledgements.append(completion)
                self.schedule()
            }
        }
    }
    private func journal(_ conn: Connection) throws -> SyncJournal {
        if let saved = try Disk.load(file, as: SyncJournal.self), saved.identity == conn.identity { return saved }
        return SyncJournal(identity: conn.identity)
    }
    func pair(_ text: String) async throws {
        if let task = active { await task.value }
        let conn = try await Connection.pair(text)
        host = conn.url.host
        status = "已配对"
        schedule()
    }
    func schedule() {
        scheduleLabels()
        reports.schedule()
        guard host != nil, UserDefaults.standard.bool(forKey: "healthRequested") else { return }
        if active != nil { again = true; return }
        retry?.cancel(); retry = nil
        active = Task {
            repeat {
                again = false
                do { try await sync(); retrySeconds = 30 }
                catch {
                    status = "待同步 · " + error.localizedDescription
                    let seconds = retrySeconds
                    retrySeconds = min(seconds * 2, 300)
                    retry?.cancel()
                    retry = Task { [weak self] in
                        try? await Task.sleep(nanoseconds: seconds * 1_000_000_000)
                        if !Task.isCancelled { self?.schedule() }
                    }
                }
            } while again
            active = nil
        }
    }
    private func scheduleLabels() {
        guard host != nil, labels.hasSyncData else { return }
        if labelTask != nil { labelsAgain = true; return }
        labelRetry?.cancel()
        labelTask = Task {
            defer { labelTask = nil }
            repeat {
                labelsAgain = false
                do {
                    guard let connection = try Connection.current() else { return }
                    try await labels.upload(to: connection)
                    labelStatus = "营养标签已同步"
                } catch {
                    labelStatus = "营养标签待同步 · " + error.localizedDescription
                    labelRetry = Task { [weak self] in
                        try? await Task.sleep(nanoseconds: 60_000_000_000)
                        if !Task.isCancelled { self?.scheduleLabels() }
                    }
                    return
                }
            } while labelsAgain
        }
    }
    func refresh(_ dates: Set<String>) {
        guard host != nil, UserDefaults.standard.bool(forKey: "healthRequested") else { return }
        explicitlyRequested.formUnion(dates)
        schedule()
    }
    func foreground() {
        scheduleLabels()
        reports.schedule()
        let now = Date()
        if let lastForeground, now.timeIntervalSince(lastForeground) < 5 { return }
        lastForeground = now
        refresh([Beijing.day(now), Beijing.day(Beijing.add(-1, to: now))])
    }
    private func finishObservers(_ completions: [() -> Void]) { for done in completions { done() } }
    func rescan() async throws {
        if let task = active { await task.value }
        guard let conn = try Connection.current() else { return }
        var j = try journal(conn)
        j.dirty.formUnion(Beijing.range(try Beijing.start(j.first), Date()))
        try Disk.save(j, file)
        schedule()
    }
    private func sync() async throws {
        var completions = acknowledgements
        acknowledgements.removeAll()
        defer { finishObservers(completions) }
        guard let conn = try Connection.current() else { return }
        var j = try journal(conn)
        let today = Date(), first = try Beijing.start(j.first)
        let requested = explicitlyRequested
        j.dirty.formUnion(requested)
        // Include midnights missed while the phone or PC was off.
        j.dirty.formUnion(Beijing.range(try Beijing.start(j.lastDiscovery), today).filter { $0 > j.lastDiscovery })
        j.lastDiscovery = Beijing.day(today)
        try Disk.save(j, file)
        explicitlyRequested.subtract(requested)
        for type in reader.observed {
            while true {
                let d = try await reader.changed(type, since: first, anchor: j.anchors[type.identifier])
                for sample in d.samples {
                    let end = min(today, max(sample.startDate, sample.endDate.addingTimeInterval(-0.001)))
                    if end >= first { j.dirty.formUnion(Beijing.range(max(sample.startDate, first), end)) }
                }
                // HealthKit deletions carry a UUID but no date. Rebuild the tracked range.
                if d.deletions > 0 { j.dirty.formUnion(Beijing.range(first, today)) }
                j.anchors[type.identifier] = try NSKeyedArchiver.archivedData(withRootObject: d.anchor, requiringSecureCoding: true)
                try Disk.save(j, file)
                if d.samples.count + d.deletions < 1500 { break }
            }
        }
        // HealthKit may suspend the process while Wi-Fi is unavailable. At this
        // point every changed day is durable and independent of a network reply.
        finishObservers(completions)
        completions.removeAll()
        while j.outbox != nil || !j.dirty.isEmpty {
            if j.outbox == nil {
                let pending = j.dirty.sorted().prefix(7)
                var days: [HealthDay] = []
                for key in pending { days.append(try await reader.summary(key)) }
                j.outbox = Batch(revision: j.revision + 1, days: days)
                j.dirty.subtract(pending)
                try Disk.save(j, file)
            }
            guard let batch = j.outbox else { break }
            status = "正在同步 \(batch.days.count) 天的摘要"
            let data = try await conn.post("v1/summaries", body: JSONEncoder().encode(batch), authenticated: true)
            struct Ack: Decodable { var revision: Int }
            guard try JSONDecoder().decode(Ack.self, from: data).revision == batch.revision else { throw AppIssue("同步版本不一致，请核对电脑上的接收端。") }
            j.revision = batch.revision
            j.outbox = nil
            j.lastAck = Date()
            try Disk.save(j, file)
        }
        // 旧日期只传运动摘要。新锚点与待发送批次一起落盘，收到回执后清除批次。
        while true {
            if j.workoutBatch == nil {
                let delta = try await reader.changed(HKObjectType.workoutType(), since: nil, anchor: j.workoutAnchor, limit: 100)
                let workouts = try await reader.workoutSummaries(delta.samples.compactMap { $0 as? HKWorkout })
                j.workoutAnchor = try NSKeyedArchiver.archivedData(withRootObject: delta.anchor, requiringSecureCoding: true)
                if workouts.isEmpty && delta.deletedIDs.isEmpty { try Disk.save(j, file); break }
                j.workoutBatch = WorkoutBatch(revision: (j.workoutRevision ?? 0) + 1, workouts: workouts, deleted: delta.deletedIDs)
                try Disk.save(j, file)
            }
            guard let batch = j.workoutBatch else { break }
            let data = try await conn.post("v1/workout-history", body: JSONEncoder().encode(batch), authenticated: true)
            guard (try JSONDecoder().decode([String:Int].self, from: data))["revision"] == batch.revision else {
                throw AppIssue("历史运动摘要回执版本有误。")
            }
            j.workoutBatch = nil
            j.workoutRevision = batch.revision
            try Disk.save(j, file)
        }
        status = j.lastAck.map { "上次同步 \(Beijing.day($0)) \(Beijing.clock($0))" } ?? "等待健康摘要"
    }
}
