import SwiftUI
import AppIntents
import PhotosUI
import UIKit
import Photos

enum MealTheme {
    static let accent = Color(uiColor: UIColor { $0.userInterfaceStyle == .dark
        ? UIColor(red: 1, green: 150/255, blue: 115/255, alpha: 1)
        : UIColor(red: 182/255, green: 64/255, blue: 39/255, alpha: 1) })
    static let onAccent = Color(uiColor: UIColor { $0.userInterfaceStyle == .dark ? UIColor(white: 0.08, alpha: 1) : .white })
}

struct DismissKeyboardOnTap: UIViewRepresentable {
    final class Host: UIView, UIGestureRecognizerDelegate {
        private weak var installed: UIWindow?
        private lazy var tap: UITapGestureRecognizer = {
            let tap = UITapGestureRecognizer(target: self, action: #selector(endInput))
            tap.cancelsTouchesInView = false; tap.delaysTouchesBegan = false; tap.delaysTouchesEnded = false; tap.delegate = self
            return tap
        }()
        override func didMoveToWindow() {
            super.didMoveToWindow()
            installed?.removeGestureRecognizer(tap); installed = window; window?.addGestureRecognizer(tap)
        }
        @objc private func endInput() { installed?.endEditing(true) }
        func gestureRecognizer(_ gestureRecognizer: UIGestureRecognizer, shouldReceive touch: UITouch) -> Bool {
            var node = touch.view
            while let view = node {
                if view is UITextInput || view is UIControl { return false }
                node = view.superview
            }
            return true
        }
        func gestureRecognizer(_ gestureRecognizer: UIGestureRecognizer, shouldRecognizeSimultaneouslyWith other: UIGestureRecognizer) -> Bool { true }
    }
    func makeUIView(context: Context) -> Host { let view = Host(); view.isUserInteractionEnabled = false; return view }
    func updateUIView(_ uiView: Host, context: Context) {}
}

struct CaptureMealIntent: AppIntent {
    static var title: LocalizedStringResource = "拍照记餐"
    static var description = IntentDescription("打开相机，为这餐生成待核对的草稿。")
    static var openAppWhenRun = true
    @MainActor func perform() async throws -> some IntentResult {
        UserDefaults.standard.set(true, forKey: "openMealCamera")
        NotificationCenter.default.post(name: .init("BodyCoach.capture"), object: nil)
        return .result()
    }
}
struct MealShortcuts: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(intent: CaptureMealIntent(), phrases: ["用\(.applicationName)拍照记餐", "在\(.applicationName)记一餐"],
                    shortTitle: "拍照记餐", systemImageName: "camera")
    }
}

@main struct BodyCoachApp: App {
    @StateObject private var engine: SyncEngine
    @StateObject private var model: AppModel
    @Environment(\.scenePhase) private var phase
    @State private var tab = 0
    @State private var camera = false
    @State private var photoPicker = false
    @State private var photos: [PhotosPickerItem] = []
    @State private var reportNotification: ReportNotification?
    @State private var progressRequest: MealProgressRoute?
    init() {
        let sync = SyncEngine()
        let app = AppModel(sync: sync)
        _engine = StateObject(wrappedValue: sync)
        _model = StateObject(wrappedValue: app)
        AppAlerts.shared.configure()
        MealBackground.shared.configure(model: app, reports: sync.reports)
    }
    var body: some Scene {
        WindowGroup {
            ZStack {
                TabView(selection: $tab) {
                    MealView(capture: openCamera, pick: { photoPicker = true }, progress: {
                        open(.progress(MealProgressRoute(day: Beijing.day(Date()))))
                    })
                        .tabItem { Label("记餐", systemImage: "fork.knife") }.tag(0)
                    HealthView().tabItem { Label("健康", systemImage: "heart.text.square") }.tag(1)
                    CoachReportsView().tabItem { Label("报告", systemImage: "doc.text") }.tag(3)
                    SettingsView().tabItem { Label("设置", systemImage: "gearshape") }.tag(2)
                }
                .accessibilityHidden(reportNotification != nil)
                .allowsHitTesting(reportNotification == nil)
                if let reportNotification {
                    ReportNotificationScreen(destination: reportNotification) { self.reportNotification = nil }
                        .background { Color(uiColor: .systemBackground).ignoresSafeArea() }
                        .id(reportNotification.id)
                }
            }
            .background(DismissKeyboardOnTap().frame(width: 0, height: 0))
            .environmentObject(model).environmentObject(engine).environmentObject(engine.labels)
            .environmentObject(engine.reports)
            .environment(\.timeZone, Beijing.zone)
            .tint(MealTheme.accent)
            .task {
                // devicectl can compare the installed app's window with the hardware display after re-signing.
                guard ProcessInfo.processInfo.arguments.contains("--report-window-size") else { return }
                for _ in 0..<20 {
                    let scenes = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
                    if let scene = scenes.first(where: { $0.activationState == .foregroundActive }),
                       let window = scene.keyWindow, window.bounds.width > 0 {
                        let size = window.bounds.size
                        let report = "FoodLog window \(Int(size.width))x\(Int(size.height)) pt scale \(scene.screen.scale)\n"
                        let bytes = Data(report.utf8)
                        FileHandle.standardOutput.write(bytes)
                        let file = URL.cachesDirectory.appendingPathComponent("FoodLog-window-size.txt")
                        try? bytes.write(to: file, options: .atomic)
                        return
                    }
                    try? await Task.sleep(for: .milliseconds(150))
                }
            }
            .onAppear { handleShortcut(); model.resumePhotos(); engine.foreground() }
            .onChange(of: phase) { _, new in
                if new == .active {
                    handleShortcut(); model.resumePhotos(); engine.foreground()
                }
                if new == .background { MealBackground.shared.scheduleRefresh(); MealBackground.shared.schedulePending() }
            }
            .task(id: phase) {
                guard phase == .active else { return }
                await AppAlerts.shared.registerPush()
                await AppAlerts.shared.permissions(ask: true)
                while !Task.isCancelled {
                    async let meals: Void = MealReminders.shared.refresh()
                    async let coach: Void = engine.reports.backgroundRefresh()
                    _ = await (meals, coach)
                    do { try await Task.sleep(for: .seconds(45)) } catch { return }
                }
            }
            .onReceive(AppAlerts.shared.$target) { target in
                guard let target else { return }
                if target.route == "meal" {
                    if target.account != nil && target.account == (try? Credentials.current().account) {
                        open(.progress(MealProgressRoute(day: target.day ?? Beijing.day(Date()), slot: target.slot)))
                    }
                }
                else if let pair = try? Connection.current()?.identity, target.pair == pair {
                    open(.report(ReportRoute(id: target.reportID ?? "", chat: target.route == "chat")))
                }
                AppAlerts.shared.target = nil
            }
            .onOpenURL { url in if let link = FoodNoteLink(url) { open(link) } }
            .sheet(item: $progressRequest) { MealProgressView(route: $0) }
            .onReceive(NotificationCenter.default.publisher(for: .init("BodyCoach.capture"))) { _ in handleShortcut() }
            .photosPicker(isPresented: $photoPicker, selection: $photos, maxSelectionCount: PhotoRecognition.selectionLimit,
                          selectionBehavior: .ordered, matching: .images)
            .onChange(of: photos) { _, selection in
                guard !selection.isEmpty else { return }
                photos = []
                model.importPhotos(count: selection.count) { index in
                    guard let bytes = try await selection[index].loadTransferable(type: Data.self) else {
                        throw AppIssue("无法打开图 \(index + 1)，请重新选取餐照。")
                    }
                    return bytes
                }
            }
            .fullScreenCover(isPresented: $camera) {
                MealCamera { data in
                    camera = false
                    guard let data else { return }
                    model.setImage(data)
                    Task {
                        do { try await MealCamera.save(data) } catch { model.error = error.localizedDescription }
                    }
                }.ignoresSafeArea()
            }
            .alert("提示", isPresented: Binding(get: { model.error != nil }, set: { if !$0 { model.error = nil } })) {
                Button("好") { model.error = nil }
            } message: { Text(model.error ?? "") }
        }
    }
    private func open(_ link: FoodNoteLink) {
        camera = false
        photoPicker = false
        switch link {
        case .progress(let route):
            reportNotification = nil
            tab = 0
            progressRequest = route
        case .report(let route):
            progressRequest = nil
            tab = 3
            if route.chat {
                let items = engine.reports.items
                let report = items[route.id] ?? items.values.max { $0.updated < $1.updated }
                reportNotification = .conversation(day: report?.day ?? Beijing.day(Date()), kind: report?.kind ?? .daily)
            } else {
                reportNotification = .article(route.id)
            }
            engine.reports.schedule()
        }
    }
    private func openCamera() {
        if UIImagePickerController.isSourceTypeAvailable(.camera) { camera = true } else { photoPicker = true }
    }
    private func handleShortcut() {
        guard UserDefaults.standard.bool(forKey: "openMealCamera"), !model.busy else { return }
        UserDefaults.standard.removeObject(forKey: "openMealCamera")
        tab = 0
        if model.meal.state != .draft { model.fresh() }
        openCamera()
    }
}

struct MealCamera: UIViewControllerRepresentable {
    let done: (Data?) -> Void
    static func save(_ data: Data) async throws {
        let access = await PHPhotoLibrary.requestAuthorization(for: .addOnly)
        guard access == .authorized || access == .limited else { throw AppIssue("餐照可继续识别。要自动保存到相册，请在系统设置中允许食记添加照片。") }
        try await PHPhotoLibrary.shared().performChanges {
            PHAssetCreationRequest.forAsset().addResource(with: .photo, data: data, options: nil)
        }
    }
    func makeCoordinator() -> Coordinator { Coordinator(done: done) }
    func makeUIViewController(context: Context) -> UIImagePickerController {
        let c = UIImagePickerController()
        c.sourceType = .camera
        c.delegate = context.coordinator
        return c
    }
    func updateUIViewController(_ uiViewController: UIImagePickerController, context: Context) {}
    final class Coordinator: NSObject, UIImagePickerControllerDelegate, UINavigationControllerDelegate {
        let done: (Data?) -> Void
        init(done: @escaping (Data?) -> Void) { self.done = done }
        func imagePickerControllerDidCancel(_ picker: UIImagePickerController) { done(nil) }
        func imagePickerController(_ picker: UIImagePickerController, didFinishPickingMediaWithInfo info: [UIImagePickerController.InfoKey: Any]) {
            if let url = info[.imageURL] as? URL, let bytes = try? Data(contentsOf: url) { done(bytes) }
            else { done((info[.originalImage] as? UIImage)?.jpegData(compressionQuality: 0.98)) }
        }
    }
}
