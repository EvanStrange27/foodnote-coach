import SwiftUI

private struct LabelArchive: Codable {
    var labels: [FoodLabel] = []
    var bindings: [String: CatalogFood] = [:]
    var sent: [String: String] = [:]
    var deleted: Set<UUID>?
}

@MainActor final class LabelLibrary: ObservableObject {
    @Published private var archive = LabelArchive()
    private var loadFailure: Error?
    var changed: (() -> Void)?
    var labels: [FoodLabel] { archive.labels }
    var hasSyncData: Bool { !archive.labels.isEmpty || !(archive.deleted ?? []).isEmpty }
    init() {
        do { archive = try Disk.load("food-labels.json", as: LabelArchive.self) ?? LabelArchive() }
        catch { loadFailure = error }
    }
    private func persist(_ next: LabelArchive) throws {
        if let failure = loadFailure { throw failure }
        try Disk.save(next, "food-labels.json")
        archive = next
    }
    func find(_ id: UUID) -> FoodLabel? { labels.first { $0.id == id } }
    func isDeleted(_ id: UUID) -> Bool { archive.deleted?.contains(id) == true }

    func delete(_ id: UUID) throws {
        guard !isDeleted(id), find(id) != nil else { return }
        var next = archive
        next.labels.removeAll { $0.id == id }
        next.deleted = (next.deleted ?? []).union([id])
        next.sent.removeValue(forKey: id.uuidString)
        try persist(next)
        changed?()
    }
    func matches(_ text: String) -> [FoodLabel] {
        let query = FoodLabel.normalized(text)
        if query.isEmpty { return labels }
        return labels.filter { label in
            ([label.name] + (label.aliases ?? [])).contains {
                let name = FoodLabel.normalized($0)
                return !name.isEmpty && (name.contains(query) || query.contains(name))
            }
        }
    }
    func capture(_ input: FoodLabel, crop: Data?) throws -> FoodLabel {
        guard !isDeleted(input.id) else { throw AppIssue("此标签已从标签库删除。") }
        var entry = input
        if let source = entry.photoHash, let old = labels.first(where: { candidate in
            guard candidate.photoHash == source else { return false }
            if let a = candidate.photoBox, let b = entry.photoBox, a.count == 4, b.count == 4 {
                let lhs = CGRect(x: a[0], y: a[1], width: a[2], height: a[3])
                let rhs = CGRect(x: b[0], y: b[1], width: b[2], height: b[3])
                let overlap = lhs.intersection(rhs)
                if !overlap.isNull && overlap.width * overlap.height > 0.6 * max(lhs.width*lhs.height, rhs.width*rhs.height) { return true }
            }
            return candidate.sameRecipe(as: entry) && candidate.name == entry.name
        }), old.id != input.id {
            var combined = old
            if old.name.isEmpty {
                combined.name = entry.name
            } else if !entry.name.isEmpty, old.name != entry.name, !(old.aliases ?? []).contains(entry.name) {
                combined.aliases = (old.aliases ?? []) + [entry.name]
            }
            if !old.ready {
                for (k,v) in entry.values where combined.values[k] == nil { combined.values[k] = v; if k == "energy" { combined.energyUnit = entry.energyUnit } }
                if !old.basisKnown { combined.basisKnown = entry.basisKnown; combined.basis = entry.basis; combined.basisAmount = entry.basisAmount }
                if combined.basisGrams == nil { combined.basisGrams = entry.basisGrams }
                if (entry.rows?.count ?? 0) > (combined.rows?.count ?? 0) { combined.rows = entry.rows }
            }
            if old.cropHash != nil { return try save(combined) }
            entry = combined
        }
        if let crop {
            try entry.attachCrop(crop)
            if let old = labels.first(where: { $0.id != entry.id && $0.cropHash == entry.cropHash && $0.name == entry.name && $0.ready && $0.sameRecipe(as: entry) }) { return old }
        }
        return try save(entry)
    }
    func identify(_ old: FoodLabel, as name: String, photoHash: String?, caption: String) throws -> FoodLabel {
        guard !name.isEmpty, name != old.name, name != "待命名的包装食品" else { return old }
        var entry = old
        var aliases = Set(old.aliases ?? [])
        let literal = FoodLabel.normalized(name)
        let registered = archive.bindings.keys.contains { $0.hasPrefix(old.id.uuidString.lowercased() + "/") }
        let namedInCaption = !literal.isEmpty && FoodLabel.normalized(caption).contains(literal)
        let firstCapture = photoHash != nil && photoHash == old.photoHash && namedInCaption && !registered
        if old.name.isEmpty || firstCapture {
            if !old.name.isEmpty { aliases.insert(old.name) }
            entry.name = name
            aliases.remove(name)
        } else {
            aliases.insert(name)
        }
        entry.aliases = aliases.isEmpty ? nil : aliases.sorted()
        return try save(entry, identifyingCapture: firstCapture)
    }
    @discardableResult func save(_ input: FoodLabel, identifyingCapture: Bool = false) throws -> FoodLabel {
        guard !isDeleted(input.id) else { throw AppIssue("此标签已从标签库删除。") }
        var entry = input
        entry.name = entry.name.trimmingCharacters(in: .whitespacesAndNewlines)
        let old = find(entry.id)
        var next = archive
        if let existing = labels.first(where: { $0.id != entry.id && entry.ready &&
            FoodLabel.normalized($0.name) == FoodLabel.normalized(entry.name) && $0.sameRecipe(as: entry) }) {
            // An unnamed capture may later be identified as a product already in the library.
            if old?.ready == false { next.labels.removeAll { $0.id == entry.id }; try persist(next) }
            return existing
        }
        if let old {
            if old == entry { return old }
            if old.ready && (!old.sameRecipe(as: entry) || (old.name != entry.name && !identifyingCapture)) {
                entry.id = UUID(); entry.revision = 1
            } else { next.labels.removeAll { $0.id == entry.id }; entry.revision = old.revision + 1 }
        }
        next.labels.insert(entry, at: 0)
        try persist(next)
        changed?()
        return entry
    }
    private func key(_ label: UUID, _ account: String) -> String { label.uuidString.lowercased() + "/" + account }
    func binding(_ label: UUID, account: String) -> CatalogFood? { archive.bindings[key(label, account)] }
    func bind(_ food: CatalogFood, label: UUID, account: String) throws {
        var next = archive
        next.bindings[key(label, account)] = food
        next.sent.removeValue(forKey: label.uuidString)
        try persist(next)
        changed?()
    }
    func upload(to connection: Connection) async throws {
        let keys = try Credentials.current()
        let account = keys.food.isEmpty ? nil : keys.account
        struct Payload: Encodable { let label: FoodLabel; let crop: Data?; let owner: String?; let food: CatalogFood? }
        struct Ack: Decodable { let id: UUID; let revision: Int?; let food: CatalogFood?; let deleted: Bool? }
        for id in (archive.deleted ?? []).sorted(by: { $0.uuidString < $1.uuidString }) {
            let key = "delete/" + id.uuidString
            if archive.sent[key] == connection.identity { continue }
            let payload = try JSONEncoder().encode(["delete": id])
            let reply = try await connection.post("v1/food-labels", body: payload, authenticated: true)
            let ack = try JSONDecoder().decode(Ack.self, from: reply)
            guard try Connection.current()?.identity == connection.identity,
                  ack.id == id, ack.deleted == true else { throw AppIssue("标签删除回执不匹配。") }
            var next = archive
            next.sent[key] = connection.identity
            try persist(next)
        }
        for entry in labels {
            guard !isDeleted(entry.id) else { continue }
            let food = account.flatMap { binding(entry.id, account: $0) }
            let stamp = "\(connection.identity)/\(account ?? "")/\(entry.revision)/\(food?.id ?? "")"
            if archive.sent[entry.id.uuidString] == stamp { continue }
            let bytes = try entry.cropHash.map { try Data(contentsOf: FoodLabel.cropURL($0)) }
            let packet = Payload(label: entry, crop: bytes, owner: account, food: food)
            let reply = try await connection.post("v1/food-labels", body: JSONEncoder().encode(packet), authenticated: true)
            let ack = try JSONDecoder().decode(Ack.self, from: reply)
            guard try Connection.current()?.identity == connection.identity, ack.id == entry.id,
                  ack.deleted == true || (ack.revision ?? 0) >= entry.revision else {
                throw AppIssue("标签同步回执不匹配。")
            }
            guard !isDeleted(entry.id) else { continue }
            if ack.deleted == true {
                try delete(entry.id)
                continue
            }
            var next = archive
            if let account, let resolved = ack.food, food == nil { next.bindings[key(entry.id, account)] = resolved }
            next.sent[entry.id.uuidString] = stamp
            try persist(next)
        }
    }
}
