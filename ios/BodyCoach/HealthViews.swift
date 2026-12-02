import SwiftUI
import HealthKit
import UniformTypeIdentifiers
import VisionKit
import AVFoundation

struct HealthView: View {
    @EnvironmentObject var sync: SyncEngine
    @State private var date = Date()
    @State private var health: HealthDay?
    @State private var native: FoodAPI.Log?
    @State private var healthMessage = ""
    @State private var foodMessage = ""
    @State private var refresh = 0
    @State private var rotation = 0.0
    @State private var refreshing = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @AppStorage("healthRequested") var requested = false
    var body: some View {
        NavigationStack {
            List {
                Section {
                    DatePicker("日期", selection: $date, in: ...Date(), displayedComponents: .date)
                    Button(requested ? "管理健康读取授权" : "连接 Apple 健康", systemImage: "heart.text.square") {
                        Task {
                            do { try await sync.reader.authorize(); sync.watch(); sync.schedule(); refresh += 1 }
                            catch { healthMessage = error.localizedDescription }
                        }
                    }
                    if requested { Text("已申请的类别可在「健康 → 头像 → App」中逐项调整。").font(.footnote).foregroundStyle(.secondary) }
                }
                Section("训记饮水") {
                    if let native, !native.water.isEmpty {
                        ForEach(Array(native.water.enumerated()), id: \.offset) { row in
                            LabeledContent(row.element.0.map(Beijing.clock) ?? "未提供时间", value: "\(row.element.1.formatted()) mL")
                        }
                    } else { Text(foodMessage.isEmpty ? "当日暂无可显示的饮水记录。" : foodMessage) }
                }
                if !healthMessage.isEmpty { Text(healthMessage).font(.footnote).foregroundStyle(.secondary) }
                if let meals = native?.meals, !meals.isEmpty {
                    Section("训记餐食") {
                        ForEach(Array(meals.enumerated()), id: \.offset) { row in Text(row.element) }
                    }
                }
                if let health {
                    Section("Apple 健康 · 当天指标") {
                        ForEach(HealthReader.types.map { ($0.key, $0.name, $0.label) } + [("sleep", "睡眠", "分钟")], id: \.0) { k, title, unit in
                            if let m = health.metrics[k] {
                                VStack(alignment: .leading) {
                                    LabeledContent(title, value: "\(m.value.formatted(.number.precision(.fractionLength(0...1)))) \(unit)")
                                    Text(m.source).font(.caption).foregroundStyle(.secondary)
                                }
                            }
                        }
                        if health.metrics.isEmpty { Text("当日未读到已授权的指标。") }
                    }
                    if !health.workouts.isEmpty {
                        Section("运动与心率") {
                            ForEach(health.workouts) { w in
                                VStack(alignment: .leading, spacing: 3) {
                                    LabeledContent(w.type, value: "\(Int(w.minutes.rounded())) 分钟")
                                    if let avg = w.avgHR { Text("平均心率 \(Int(avg.rounded())) 次/分").font(.footnote) }
                                    if let max = w.maxHR { Text("峰值心率 \(Int(max.rounded())) 次/分").font(.footnote) }
                                    Text(w.source).font(.caption).foregroundStyle(.secondary)
                                }
                            }
                        }
                    }
                }
            }
            .navigationTitle("健康")
            .toolbar {
                Button {
                    guard !refreshing else { return }
                    refreshing = true
                    if !reduceMotion { withAnimation(.easeInOut(duration: 0.65)) { rotation += 360 } }
                    refresh += 1; sync.refresh([Beijing.day(date)])
                } label: {
                    Image(systemName: reduceMotion && refreshing ? "hourglass" : "arrow.clockwise").rotationEffect(.degrees(rotation))
                }.disabled(refreshing).accessibilityLabel(refreshing ? "正在刷新" : "刷新")
            }
            .task(id: "\(Beijing.day(date))/\(refresh)/\(requested)") { await load() }
        }
    }
    @MainActor private func load() async {
        let day = Beijing.day(date)
        defer { if !Task.isCancelled { refreshing = false } }
        native = nil; health = nil; foodMessage = "正在读取训记…"; healthMessage = requested ? "正在读取健康…" : ""
        async let food: Void = loadNative(day)
        if requested {
            do {
                let result = try await sync.reader.summary(day)
                try Task.checkCancellation()
                health = result; healthMessage = ""
            } catch { if !Task.isCancelled { healthMessage = error.localizedDescription } }
        }
        await food
    }
    @MainActor private func loadNative(_ day: String) async {
        do {
            let keys = try Credentials.current()
            guard !keys.food.isEmpty else { throw AppIssue("在设置中导入训记指南后可查看。") }
            let log = try await FoodAPI.log(day: day, keys: keys)
            try Task.checkCancellation()
            native = log; foodMessage = ""
            await MealReminders.shared.update(log, day: day, account: keys.account)
        } catch { if !Task.isCancelled { foodMessage = error.localizedDescription } }
    }
}

struct SettingsView: View {
    @EnvironmentObject var sync: SyncEngine
    @EnvironmentObject var model: AppModel
    @State private var keys = Credentials()
    @State private var importing = false
    @State private var scanner = false
    @State private var status = ""
    @State private var pairedBusy = false
    @State private var manual = ""
    @AppStorage("foodSource") private var source = ""
    @AppStorage("alerts.reports") private var reportAlerts = true
    @AppStorage("alerts.replies") private var replyAlerts = true
    @AppStorage("alerts.meals") private var mealAlerts = true
    @ObservedObject private var alerts = AppAlerts.shared
    var body: some View {
        NavigationStack {
            Form {
                Section {
                    Toggle("教练报告", isOn: $reportAlerts)
                        .onChange(of: reportAlerts) { _, _ in Task { await alerts.registerPush(force: true) } }
                    Toggle("教练回复", isOn: $replyAlerts)
                        .onChange(of: replyAlerts) { _, _ in Task { await alerts.registerPush(force: true) } }
                    Toggle("饭点摄入提醒", isOn: $mealAlerts)
                        .onChange(of: mealAlerts) { _, enabled in
                            if !enabled { MealReminders.shared.clear() }
                            Task { await alerts.registerPush(force: true); if enabled { await MealReminders.shared.refresh(force: true) } }
                        }
                    LabeledContent("教练通知", value: alerts.remoteCoach ? "Bark 推送" : "设备同步后提醒")
                    LabeledContent("饭点通知", value: alerts.remoteMeals ? "Bark 推送" : "本机提醒")
                    if alerts.authorization == .denied, let url = URL(string: UIApplication.openNotificationSettingsURLString) {
                        Link("在系统设置中允许通知", destination: url)
                    }
                } header: { Text("通知") } footer: {
                    Text("按北京时间 08:00、11:00、17:00、19:30 提醒。根据最近的训记登记和各餐累计进度选择食物，达到进度后取消相应提醒。")
                }
                Section("训记") {
                    Button("从原指南导入饮食授权", systemImage: "doc.badge.arrow.up") { importing = true }
                    LabeledContent("饮食与官方食物搜索", value: keys.food.isEmpty || keys.search.isEmpty ? "未导入" : "已配置")
                }
                Section {
                    TextField("HTTPS Base URL（含版本路径）", text: $keys.base).keyboardType(.URL)
                    TextField("多模态模型名称", text: $keys.model)
                    SecureField("模型 API Key", text: $keys.aiKey)
                    Button("保存模型设置") {
                        do { try keys.save(); model.resumePhotos(); status = "模型设置已存入本机钥匙串。" } catch { status = error.localizedDescription }
                    }
                } header: { Text("餐照识别模型") } footer: { Text("拍照或选图后，食记会将餐照发送给此视觉模型，读取包装营养表并估算份量。支持带图片输入的 Chat Completions 接口。") }
                Section {
                    TextField("训记在健康中的来源名称或 Bundle ID", text: $source)
                    Button("按此来源重新汇总") { Task { do { try await sync.rescan(); status = "来源设置已保存。" } catch { status = error.localizedDescription } } }
                } header: { Text("营养数据来源") } footer: { Text("留空时优先使用名称含「训记」或「xunji」的来源。每项每天只采用一个来源。") }
                Section {
                    if let host = sync.host { LabeledContent("电脑地址", value: host) }
                    Text(sync.status).font(.subheadline)
                    if !sync.labelStatus.isEmpty { Text(sync.labelStatus).font(.footnote) }
                    Button("扫码配对电脑", systemImage: "qrcode.viewfinder") {
                        Task {
                            let allowed = await AVCaptureDevice.requestAccess(for: .video)
                            if allowed && DataScannerViewController.isSupported && DataScannerViewController.isAvailable { scanner = true }
                            else { status = "当前设备无法扫码，可从配对二维码拷贝文本后粘贴。" }
                        }
                    }
                    DisclosureGroup("粘贴配对码") {
                        SecureField("二维码中的配对文本", text: $manual)
                        Button("配对") { pair(manual) }.disabled(manual.isEmpty)
                    }
                    if sync.host != nil { Button("立即同步") { sync.schedule() } }
                } header: { Text("电脑接收端") } footer: { Text("配对后同步营养标签、裁图和教练报告。健康摘要首次同步最近 28 天，之后补传变化。") }
                if !status.isEmpty { Section { Text(status).font(.footnote) } }
            }
            .textInputAutocapitalization(.never).autocorrectionDisabled()
            .navigationTitle("设置")
            .disabled(pairedBusy)
            .onAppear { do { keys = try Credentials.current() } catch { status = error.localizedDescription } }
            .fileImporter(isPresented: $importing, allowedContentTypes: [.item]) { result in
                do {
                    let file = try result.get()
                    let scoped = file.startAccessingSecurityScopedResource()
                    defer { if scoped { file.stopAccessingSecurityScopedResource() } }
                    guard (try file.resourceValues(forKeys: [.fileSizeKey]).fileSize ?? 0) < 3_000_000 else { throw AppIssue("请选择训记导出的文本指南。") }
                    try keys.importGuide(String(contentsOf: file, encoding: .utf8))
                    try keys.save(); status = "已导入个人饮食和官方食物搜索授权。"
                    MealReminders.shared.clear()
                    Task { await MealReminders.shared.refresh(force: true) }
                } catch { status = error.localizedDescription }
            }
            .sheet(isPresented: $scanner) {
                NavigationStack {
                    QRScanner(found: { code in scanner = false; pair(code) },
                              failed: { message in scanner = false; status = message })
                        .navigationTitle("扫描电脑上的配对码").navigationBarTitleDisplayMode(.inline)
                        .toolbar { Button("取消") { scanner = false } }
                }
            }
        }
    }
    private func pair(_ code: String) {
        guard !pairedBusy else { return }
        pairedBusy = true; status = "正在连接电脑…"; manual = ""
        Task {
            defer { pairedBusy = false }
            do { try await sync.pair(code); status = "电脑已配对。" } catch { status = error.localizedDescription }
        }
    }
}
private struct QRScanner: UIViewControllerRepresentable {
    let found: (String) -> Void
    let failed: (String) -> Void
    func makeCoordinator() -> Coordinator { Coordinator(found: found) }
    func makeUIViewController(context: Context) -> DataScannerViewController {
        let vc = DataScannerViewController(recognizedDataTypes: [.barcode(symbologies: [.qr])], qualityLevel: .balanced,
                                           recognizesMultipleItems: false, isGuidanceEnabled: true, isHighlightingEnabled: true)
        vc.delegate = context.coordinator
        DispatchQueue.main.async {
            do { try vc.startScanning() } catch { failed(error.localizedDescription) }
        }
        return vc
    }
    func updateUIViewController(_ uiViewController: DataScannerViewController, context: Context) {}
    final class Coordinator: NSObject, DataScannerViewControllerDelegate {
        let found: (String) -> Void
        var used = false
        init(found: @escaping (String) -> Void) { self.found = found }
        func dataScanner(_ dataScanner: DataScannerViewController, didAdd addedItems: [RecognizedItem], allItems: [RecognizedItem]) {
            for case .barcode(let barcode) in addedItems {
                if !used, let value = barcode.payloadStringValue { used = true; dataScanner.stopScanning(); found(value) }
            }
        }
    }
}
