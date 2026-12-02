import Foundation
import SwiftUI

struct MealShelf: Codable {
    var current = Meal()
    var history: [Meal] = []
}
private struct PendingPhoto: Codable, Identifiable {
    var id = UUID()
    var note: String
    var parts: [Portion]?
    var imageCount: Int?
    var count: Int { min(max(imageCount ?? 1, 1), PhotoRecognition.selectionLimit) }
    var files: [String] {
        (0..<count).map { index in
            "meal-photo-" + id.uuidString + (index == 0 ? "" : "-\(index + 1)") + ".image"
        }
    }
}

@MainActor final class AppModel: ObservableObject {
    @Published private(set) var shelf = MealShelf()
    @Published var busy = false
    @Published var activity = ""
    @Published var error: String?
    @Published var preview = false
    @Published var checked = FoodAPI.Log()
    @Published var auditText: [String] = []
    @Published private(set) var images: [Data] = []
    @Published var photoStatus = ""
    @Published var photoLabels: [FoodLabel] = []
    private var photoTask: Task<[PhotoRecognition.Item], Error>?
    private var runningPhotos: [UUID: Task<[PhotoRecognition.Item], Error>] = [:]
    private var readTask: Task<Void, Never>?
    private var actionTask: Task<Void, Never>?
    private var pendingPhotos: [PendingPhoto] = []
    private var photoStoreAvailable = true
    private var initialNote = ""
    private var photoOverrides: [UUID: FoodLabel] = [:]
    let sync: SyncEngine
    private var available = true
    var meal: Meal { shelf.current }
    init(sync: SyncEngine) {
        self.sync = sync
        do {
            if var saved = try Disk.load("meals.json", as: MealShelf.self) {
                if saved.current.state == .sending {
                    saved.current.state = .uncertain
                    try Disk.save(saved, "meals.json")
                }
                shelf = saved
            }
        } catch { available = false; self.error = "无法读取餐食草稿：\(error.localizedDescription)" }
        do { pendingPhotos = try Disk.load("photo-inbox.json", as: [PendingPhoto].self) ?? [] }
        catch { photoStoreAvailable = false; self.error = "无法读取待识别照片：\(error.localizedDescription)" }
    }
    private func save(_ next: MealShelf) throws {
        guard available else { throw AppIssue("请先恢复可读取的本地草稿。") }
        try Disk.save(next, "meals.json")
        shelf = next
    }
    private func put(_ m: Meal) throws {
        var next = shelf
        next.current = m
        try save(next)
    }
    func edit(_ change: (inout Meal) -> Void) {
        guard !busy, meal.state == .draft else { return }
        do { var next = meal; change(&next); try put(next) }
        catch { self.error = error.localizedDescription }
    }
    func fresh() {
        guard !busy else { return }
        do {
            var next = shelf
            if !meal.parts.isEmpty || meal.photoID != nil || meal.pendingRecognition != nil || meal.state != .draft {
                next.history.insert(meal, at: 0)
            }
            next.current = Meal()
            try save(next)
            clearPhoto(); auditText = []; checked = FoodAPI.Log()
        } catch { self.error = error.localizedDescription }
    }
    func restore(_ entry: Meal) {
        guard !busy else { return }
        do {
            var next = shelf
            next.history.removeAll { $0.id == entry.id }
            if !meal.parts.isEmpty || meal.photoID != nil || meal.pendingRecognition != nil || meal.state != .draft {
                next.history.insert(meal, at: 0)
            }
            next.current = entry
            try save(next)
            clearPhoto(); auditText = []; checked = FoodAPI.Log()
            resumePhotos()
        } catch { self.error = error.localizedDescription }
    }
    func perform(_ label: String, _ job: @escaping () async throws -> Void) {
        guard !busy else { return }
        busy = true; activity = label
        actionTask = Task {
            let runtime = MealBackground.shared
            let token = runtime.begin(label, userInitiated: true) { [weak self] in self?.actionTask?.cancel() }
            var success = false
            defer { actionTask = nil; busy = false; activity = ""; runtime.finish(token, success: success) }
            do { try await job(); success = true } catch { self.error = error.localizedDescription }
        }
    }
    func setImage(_ data: Data) {
        guard !busy, meal.state == .draft else { return }
        do {
            let ticket = try newPhotoBatch(count: 1)
            try savePhotoBatch(ticket) { urls in [try stagePhoto(data, at: urls[0])] }
            resumePhotos(userInitiated: true)
        } catch { self.error = error.localizedDescription }
    }

    func importPhotos(count: Int, load: @escaping (Int) async throws -> Data) {
        guard !busy, meal.state == .draft else { return }
        perform("载入 \(count) 张餐照") {
            let ticket = try self.newPhotoBatch(count: count)
            let urls = try ticket.files.map(Disk.file)
            do {
                var thumbnails: [Data] = []
                for (index, url) in urls.enumerated() {
                    let photo = try await load(index)
                    try Task.checkCancellation()
                    thumbnails.append(try self.stagePhoto(photo, at: url))
                }
                try self.attachPhotoBatch(ticket, thumbnails: thumbnails)
            } catch {
                for url in urls { try? FileManager.default.removeItem(at: url) }
                throw error
            }
            self.resumePhotos(userInitiated: true)
        }
    }

    private func newPhotoBatch(count: Int) throws -> PendingPhoto {
        guard photoStoreAvailable else { throw AppIssue("请先恢复本机待识别照片。") }
        guard (1...PhotoRecognition.selectionLimit).contains(count) else { throw AppIssue("请选择 1 到 6 张餐照。") }
        return PendingPhoto(note: meal.photoNote ?? "", imageCount: count)
    }

    private func stagePhoto(_ data: Data, at url: URL) throws -> Data {
        let thumbnail = try PhotoRecognition.jpeg(data, maxPixelSize: 480)
        try data.write(to: url, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
        return thumbnail
    }

    private func savePhotoBatch(_ ticket: PendingPhoto, prepare: ([URL]) throws -> [Data]) throws {
        let urls = try ticket.files.map(Disk.file)
        do { try attachPhotoBatch(ticket, thumbnails: prepare(urls)) }
        catch {
            for url in urls { try? FileManager.default.removeItem(at: url) }
            throw error
        }
    }

    private func attachPhotoBatch(_ ticket: PendingPhoto, thumbnails: [Data]) throws {
        let previous = meal.photoID
        try storePhotos(pendingPhotos + [ticket])
        var next = meal
        next.photoID = ticket.id
        if previous != nil && next.pendingRecognition?.photoID == previous { next.pendingRecognition = nil }
        do { try put(next) }
        catch {
            try? storePhotos(pendingPhotos.filter { $0.id != ticket.id })
            throw error
        }
        if let previous { runningPhotos[previous]?.cancel() }
        clearPhoto()
        images = thumbnails
        initialNote = ticket.note
    }
    private func storePhotos(_ value: [PendingPhoto]) throws {
        try Disk.save(value, "photo-inbox.json")
        pendingPhotos = value
    }
    private func referenced(_ id: UUID) -> Bool { meal.photoID == id || shelf.history.contains(where: { $0.photoID == id }) }
    private func discard(_ ticket: PendingPhoto) throws {
        try storePhotos(pendingPhotos.filter { $0.id != ticket.id })
        for url in try ticket.files.map(Disk.file) where FileManager.default.fileExists(atPath: url.path) {
            try FileManager.default.removeItem(at: url)
        }
    }
    func resumePhotos(userInitiated: Bool = false) {
        guard photoStoreAvailable else { return }
        defer { resumeQueuedReads(userInitiated: userInitiated) }
        do {
            let keys = try Credentials.current()
            let active = pendingPhotos.first { $0.id == meal.photoID }
            if let active, images.isEmpty {
                images = try active.files.map { name in
                    try PhotoRecognition.jpeg(Data(contentsOf: Disk.file(name)), maxPixelSize: 480)
                }
                initialNote = active.note
            }
            if let active, let parts = active.parts {
                let items = parts.map { PhotoRecognition.Item(part: $0, box: nil) }
                photoTask = Task { items }; showPhotoResult(items)
            }
            guard !keys.aiKey.isEmpty, !keys.model.isEmpty else {
                if active?.parts == nil && active != nil { photoStatus = "配置视觉模型后即可识别。照片已保存在草稿。" }
                return
            }
            for ticket in pendingPhotos {
                if !referenced(ticket.id) {
                    runningPhotos[ticket.id]?.cancel()
                    try discard(ticket)
                    continue
                }
                guard ticket.count == 1, ticket.parts == nil else { continue }
                let task = runningPhotos[ticket.id] ?? start(ticket, keys: keys, userInitiated: userInitiated)
                if ticket.id == meal.photoID { photoTask = task; photoStatus = "模型正在读取餐照和包装营养表…" }
            }
        } catch { self.error = error.localizedDescription }
    }
    private func showPhotoResult(_ items: [PhotoRecognition.Item]) {
        photoLabels = items.compactMap { $0.part.label }
        photoStatus = photoLabels.isEmpty ? "餐照已识别" : "已保存 \(photoLabels.count) 张包装营养表"
    }
    private func start(_ ticket: PendingPhoto, keys: Credentials, userInitiated: Bool) -> Task<[PhotoRecognition.Item], Error> {
        let task = Task {
            let runtime = MealBackground.shared
            let token = runtime.begin("等待餐照识别", userInitiated: userInitiated) { [weak self] in
                self?.runningPhotos[ticket.id]?.cancel()
            }
            var success = false
            defer { runningPhotos.removeValue(forKey: ticket.id); runtime.finish(token, success: success) }
            do {
                runtime.progress("照片已准备，等候模型返回", percent: 15)
                let items = try await analyze(ticket.files.map(Disk.file), note: ticket.note, keys: keys)
                try Task.checkCancellation()
                if referenced(ticket.id), let i = pendingPhotos.firstIndex(where: { $0.id == ticket.id }) {
                    var next = pendingPhotos; next[i].parts = items.map(\.part); try storePhotos(next)
                } else { try discard(ticket) }
                if meal.photoID == ticket.id { showPhotoResult(items) }
                success = true
                return items
            } catch {
                if meal.photoID == ticket.id { photoStatus = "照片已保留，可重试。\(error.localizedDescription)"; photoTask = nil }
                throw error
            }
        }
        runningPhotos[ticket.id] = task
        return task
    }
    private func clearPhoto() {
        photoTask = nil; images = []; photoLabels = []; photoStatus = ""; photoOverrides = [:]
    }
    func removePhoto() {
        guard !busy, meal.state == .draft, let id = meal.photoID else { return }
        do {
            var next = meal; next.photoID = nil; next.photoNote = nil
            if next.pendingRecognition?.photoID == id { next.pendingRecognition = nil }
            try put(next)
            runningPhotos[id]?.cancel()
            clearPhoto()
            if let ticket = pendingPhotos.first(where: { $0.id == id }) { try discard(ticket) }
        } catch { self.error = error.localizedDescription }
    }
    private func analyze(_ photos: [URL], note: String, keys: Credentials,
                         previous: [FoodLabel] = []) async throws -> [PhotoRecognition.Item] {
        let jpegs = try await Task.detached(priority: .userInitiated) {
            try photos.map { url in
                let data = try Data(contentsOf: url)
                guard photos.count > 1 else { return try PhotoRecognition.jpeg(data) }
                let jpeg = try PhotoRecognition.jpeg(data, maxPixelSize: 2048)
                if jpeg.count <= 1_200_000 { return jpeg }
                return try PhotoRecognition.jpeg(data, maxPixelSize: 1500, quality: 0.76)
            }
        }.value
        try Task.checkCancellation()
        let previous = previous.filter { sync.labels.find($0.id) != nil }
        // The single-photo preview may have matched a label from a different photograph.
        let previewSource = !previous.isEmpty && photos.count == 1
            ? (try? Data(contentsOf: photos[0])).map(FoodLabel.digest) : nil
        let saved = previous + (note.isEmpty ? [] : sync.labels.matches(note)).filter { l in !previous.contains { $0.id == l.id } }
        let result = try await PhotoRecognition.recognize(jpegs, keys: keys, note: note, saved: saved, fromPhoto: previous)
        var accepted: [PhotoRecognition.Item] = []
        for var item in result {
            try Task.checkCancellation()
            if var label = item.part.label, !photos.isEmpty, !saved.contains(where: { $0.id == label.id }) {
                var crop: Data?
                if let index = item.photoIndex, photos.indices.contains(index) {
                    let original = try Data(contentsOf: photos[index])
                    let box = item.box
                    label.photoHash = FoodLabel.digest(original); label.photoBox = box
                    crop = try await Task.detached { try LabelPhoto.crop(original, box: box) }.value
                }
                try Task.checkCancellation()
                item.part.label = try sync.labels.capture(label, crop: crop)
            } else if let existing = item.part.label, sync.labels.find(existing.id) != nil,
                      previous.contains(where: { $0.id == existing.id }) {
                item.part.label = try sync.labels.identify(existing, as: item.part.keyword, photoHash: previewSource, caption: note)
            } else if item.part.label == nil {
                let names = sync.labels.matches(item.part.keyword)
                if names.count == 1 { assign(names[0], to: &item.part) }
                else if names.count > 1 { item.part.labelCandidates = names.map(\.id) }
            }
            accepted.append(item)
        }
        return accepted
    }
    private func assign(_ label: FoodLabel, to part: inout Portion) {
        let count = part.quantity, unit = part.unitName
        part.keyword = label.title; part.label = label; part.choices = []; part.selectedID = ""; part.labelCandidates = nil
        part.pendingLookup = nil
        if let measure = label.availableMeasures.first(where: { $0.name == unit }) {
            part.grams = count * measure.grams; part.estimatedUnit = nil
        }
    }
    func useLabel(_ label: FoodLabel, for id: UUID? = nil) {
        edit { m in
            if let id, let i = m.parts.firstIndex(where: { $0.id == id }) { assign(label, to: &m.parts[i]) }
            else { m.parts.append(Portion(keyword: label.title, grams: 0, label: label)) }
        }
    }
    func saveLabel(_ entry: FoodLabel, for id: UUID?, crop: Data? = nil) throws {
        if sync.labels.isDeleted(entry.id) {
            guard let id, let original = meal.parts.first(where: { $0.id == id })?.label else {
                throw AppIssue("此标签已从标签库删除。")
            }
            var edited = entry
            edited.name = edited.name.trimmingCharacters(in: .whitespacesAndNewlines)
            if !original.sameRecipe(as: edited) || original.name != edited.name {
                edited.id = UUID()
                edited.revision = 1
            }
            if let crop { try edited.attachCrop(crop) }
            useLabel(edited, for: id)
            return
        }
        let saved = try crop.map { try sync.labels.capture(entry, crop: $0) } ?? sync.labels.save(entry)
        if let id { useLabel(saved, for: id) }
        if photoLabels.contains(where: { $0.id == entry.id }) { photoOverrides[entry.id] = saved }
        if let i = pendingPhotos.firstIndex(where: { $0.id == meal.photoID }), let parts = pendingPhotos[i].parts {
            var photos = pendingPhotos
            photos[i].parts = parts.map { part in
                var updated = part
                if part.label?.id == entry.id { assign(saved, to: &updated) }
                return updated
            }
            try storePhotos(photos)
        }
        photoLabels = photoLabels.map { $0.id == entry.id ? saved : $0 }
    }
    var currentPhoto: Data? { photo(at: 0) }
    func photo(at index: Int) -> Data? {
        guard let ticket = pendingPhotos.first(where: { $0.id == meal.photoID }), ticket.files.indices.contains(index),
              let url = try? Disk.file(ticket.files[index]) else { return nil }
        return try? Data(contentsOf: url)
    }
    var hasPendingMealReads: Bool {
        pendingPhotos.contains { $0.count == 1 && $0.parts == nil && referenced($0.id) } ||
        (meal.state == .draft && (meal.pendingRecognition != nil || meal.parts.contains { $0.pendingLookup != nil }))
    }

    func resumeMealReadsAndWait() async {
        resumePhotos()
        let photos = Array(runningPhotos.values)
        for photo in photos { _ = try? await photo.value }
        await readTask?.value
    }

    private func match(_ id: UUID, keyword: String, keys: Credentials) async throws {
        try Task.checkCancellation()
        let mealID = meal.id
        let foods = try await FoodAPI.search(keyword, keys: keys)
        try Task.checkCancellation()
        guard meal.id == mealID, meal.state == .draft, meal.owner == keys.account,
              try Credentials.current().account == keys.account,
              let i = meal.parts.firstIndex(where: { $0.id == id && $0.pendingLookup == keyword }) else { return }
        var next = meal
        next.parts[i].pendingLookup = nil
        if next.parts[i].keyword.trimmingCharacters(in: .whitespacesAndNewlines) == keyword && next.parts[i].label == nil {
            next.parts[i].choices = foods
            next.parts[i].selectedID = CatalogFood.suggestedID(for: keyword, from: foods)
        }
        try put(next)
        if foods.isEmpty { throw AppIssue("「\(keyword)」没有可换算的官方食物，可以换一个搜索词。") }
    }

    private func queueRead(_ change: (inout Meal) throws -> Void) {
        guard !busy, meal.state == .draft else { return }
        do {
            let keys = try Credentials.current()
            guard meal.owner == nil || meal.owner == keys.account else { throw AppIssue("请切换回这份草稿的饮食授权。") }
            var next = meal; next.owner = keys.account
            try change(&next)
            try put(next)
            resumeQueuedReads(userInitiated: true)
        } catch { self.error = error.localizedDescription }
    }

    func search(_ id: UUID) {
        queueRead { next in
            guard let i = next.parts.firstIndex(where: { $0.id == id }) else { return }
            let keyword = next.parts[i].keyword.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !keyword.isEmpty else { throw AppIssue("先填写搜索词。") }
            next.parts[i].pendingLookup = keyword
        }
    }

    func recognize(description: String? = nil) {
        guard (meal.photoID != nil && !images.isEmpty) || description?.isEmpty == false else { return }
        queueRead { next in
            next.pendingRecognition = MealRecognitionRequest(note: description ?? next.photoNote ?? "",
                                                            photoID: description == nil ? next.photoID : nil)
        }
    }

    private func resumeQueuedReads(userInitiated: Bool) {
        guard readTask == nil, !busy, meal.state == .draft,
              meal.pendingRecognition != nil || meal.parts.contains(where: { $0.pendingLookup != nil }) else { return }
        busy = true
        activity = meal.pendingRecognition == nil ? "查找官方食物" : "核对食物和个人份量"
        readTask = Task {
            let runtime = MealBackground.shared
            let token = runtime.begin(activity, userInitiated: userInitiated) { [weak self] in self?.readTask?.cancel() }
            var success = false
            defer { readTask = nil; busy = false; activity = ""; runtime.finish(token, success: success) }
            do {
                let keys = try Credentials.current()
                guard keys.account == meal.owner else { throw AppIssue("请切换回这份草稿的饮食授权。") }
                if let request = meal.pendingRecognition { try await applyRecognition(request, keys: keys) }
                let lookups = meal.parts.filter { $0.pendingLookup != nil }
                var errors: [String] = []
                for (i, part) in lookups.enumerated() {
                    try Task.checkCancellation()
                    guard let keyword = part.pendingLookup else { continue }
                    activity = "匹配官方食物 \(i+1)/\(lookups.count)"
                    runtime.progress(activity, percent: 45 + Int64(50*i/max(1, lookups.count)))
                    do { try await match(part.id, keyword: keyword, keys: keys) }
                    catch { errors.append("\(keyword)：\(error.localizedDescription)") }
                }
                if !errors.isEmpty { throw AppIssue(errors.joined(separator: "\n")) }
                success = true
            } catch {
                if !Task.isCancelled { self.error = error.localizedDescription }
            }
        }
    }

    private func applyRecognition(_ request: MealRecognitionRequest, keys: Credentials) async throws {
        let mealID = meal.id
        var initial: [PhotoRecognition.Item]?
        var photos: [URL] = []
        if let photo = request.photoID {
            guard photo == meal.photoID, let batch = pendingPhotos.first(where: { $0.id == photo }) else {
                throw AppIssue("请重新选择要识别的餐照。")
            }
            photos = try batch.files.map(Disk.file)
            if let task = photoTask { initial = try await task.value }
        }
        try Task.checkCancellation()
        let recognized: [PhotoRecognition.Item]
        if let initial, request.note == initialNote { recognized = initial }
        else {
            recognized = try await analyze(photos, note: request.note, keys: keys, previous: initial?.compactMap { $0.part.label } ?? [])
        }
        try Task.checkCancellation()
        guard meal.id == mealID, meal.state == .draft, meal.pendingRecognition?.id == request.id,
              try Credentials.current().account == keys.account else { return }
        var next = meal
        next.parts += recognized.map { item in
            var part = item.part
            if let label = part.label, let correction = photoOverrides[label.id] { assign(correction, to: &part) }
            if part.label == nil && part.labelCandidates == nil { part.pendingLookup = part.keyword }
            return part
        }
        next.pendingRecognition = nil
        if request.photoID != nil { next.photoNote = nil; next.photoID = nil }
        // Save portions and remaining searches together; a relaunch cannot append a second copy.
        try put(next)
        if let photo = request.photoID {
            clearPhoto()
            if let consumed = pendingPhotos.first(where: { $0.id == photo }) { try discard(consumed) }
        }
    }
    func review() {
        guard meal.ready, meal.state == .draft else { return }
        perform("核对训记当日记录") {
            let keys = try Credentials.current()
            guard !keys.food.isEmpty, self.meal.owner == nil || self.meal.owner == keys.account else { throw AppIssue("请核对当前训记饮食授权。") }
            var owned = self.meal; owned.owner = keys.account; try self.put(owned)
            self.checked = try await FoodAPI.log(day: self.meal.day, keys: keys)
            await MealReminders.shared.update(self.checked, day: self.meal.day, account: keys.account)
            self.preview = true
        }
    }
    func confirm() {
        guard !busy, preview, meal.ready, meal.state == .draft else { return }
        preview = false
        perform("保存到训记") {
            let keys = try Credentials.current()
            var m = self.meal
            guard keys.account == m.owner else { throw AppIssue("当前账号已变化，请重新核对。") }
            var resolved: [UUID: CatalogFood] = [:]
            for label in m.parts.compactMap(\.label) where resolved[label.id] == nil {
                if let food = self.sync.labels.binding(label.id, account: keys.account) { resolved[label.id] = food }
                else {
                    self.activity = "登记包装食品 · " + label.title
                    let food = try await FoodAPI.register(label, keys: keys)
                    try self.sync.labels.bind(food, label: label.id, account: keys.account)
                    resolved[label.id] = food
                }
            }
            self.activity = "保存这餐"
            if UserDefaults.standard.bool(forKey: "healthRequested") { m.baseline = try? await self.sync.reader.audit(m) }
            m.state = .sending
            try self.put(m)
            do {
                m.receipt = try await FoodAPI.submit(m, keys: keys, labelFoods: resolved)
                m.state = .saved
                try self.put(m)
            } catch let rejection as ServiceRejection {
                m.state = .draft
                try self.put(m)
                throw rejection
            } catch {
                m.state = .uncertain
                try self.put(m)
                throw AppIssue("结果待核对。请查看训记当日明细，这份草稿已保留。")
            }
            self.sync.schedule()
            await MealReminders.shared.refresh(force: true)
        }
    }
    func reconcile() {
        perform("核对当日来源") {
            let keys = try Credentials.current()
            guard self.meal.owner == keys.account else { throw AppIssue("请切换回登记这餐的训记授权。") }
            self.checked = try await FoodAPI.log(day: self.meal.day, keys: keys)
            if self.meal.state == .uncertain, self.checked.requestIDs.contains(self.meal.id.uuidString.lowercased()) {
                var verified = self.meal
                verified.receipt = try JSONSerialization.data(withJSONObject: ["query_client_request_id": verified.id.uuidString])
                verified.state = .saved
                try self.put(verified)
            }
            guard UserDefaults.standard.bool(forKey: "healthRequested") else {
                self.auditText = ["请先在健康页申请读取权限。"]; return
            }
            let m = self.meal, current = try await self.sync.reader.audit(m)
            self.auditText = HealthReader.types.compactMap { spec in
                guard let expected = m.total.healthValues[spec.key] else { return nil }
                guard let now = current[spec.key] else { return "\(spec.name) · 未读到训记来源" }
                let before = m.baseline?[spec.key]
                guard m.baseline != nil, before == nil || before?.source == now.source else {
                    return "\(spec.name) · 当日有 \(now.value.formatted()) \(spec.label)，缺少可比的保存前记录"
                }
                let delta = now.value - (before?.value ?? 0)
                let matches = expected > 0 && abs(delta - expected) <= max(0.15, expected * 0.015)
                let msg = matches ? "来源增量吻合，待逐笔核对" : "尚未核实这餐的同步"
                return "\(spec.name) · 日合计变化 \(delta.formatted()) \(spec.label) · \(msg)"
            }
        }
    }
}
