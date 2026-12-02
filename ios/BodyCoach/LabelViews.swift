import SwiftUI
import PhotosUI

struct LabelLibraryView: View {
    @EnvironmentObject private var library: LabelLibrary
    @EnvironmentObject private var model: AppModel
    @Environment(\.dismiss) private var dismiss
    @State private var query = ""
    @State private var editing: FoodLabel?
    @State private var removing: FoodLabel?
    var body: some View {
        NavigationStack {
            List {
                Section {
                    TextField("食品名称，或「这次吃了半份燕麦片」", text: $query, axis: .vertical)
                    if !query.trimmingCharacters(in: .whitespaces).isEmpty {
                        Button("让模型按描述添加", systemImage: "text.bubble") { model.recognize(description: query); dismiss() }
                    }
                }
                Section {
                    ForEach(library.matches(query)) { item in
                        VStack(alignment: .leading, spacing: 5) {
                            Text(item.title).font(.headline)
                            Text(item.summary).font(.footnote).foregroundStyle(.secondary)
                            HStack {
                                Button("添加到这餐") { model.useLabel(item); dismiss() }
                                Spacer()
                                Button("查看营养表") { editing = item }
                                Menu {
                                    Button("删除标签", systemImage: "trash", role: .destructive) { removing = item }
                                } label: {
                                    Image(systemName: "ellipsis.circle")
                                        .padding(.leading, 6)
                                        .accessibilityLabel("管理 " + item.title)
                                }
                            }.buttonStyle(.borderless)
                        }
                    }
                    if library.matches(query).isEmpty {
                        Text(library.labels.isEmpty ? "拍下包装营养表后，可以在这里找到它。" : "没有找到相符标签。")
                            .foregroundStyle(.secondary)
                    }
                }
            }.navigationTitle("营养标签库").toolbar { Button("完成") { dismiss() } }
            .sheet(item: $editing) { LabelEditor(entry: $0, partID: nil) }
            .confirmationDialog("删除标签", isPresented: Binding(get: { removing != nil }, set: { if !$0 { removing = nil } }),
                                titleVisibility: .visible, presenting: removing) { item in
                Button("删除「\(item.title)」", role: .destructive) {
                    do { try library.delete(item.id) }
                    catch { model.error = error.localizedDescription }
                }
            } message: { item in
                Text("「\(item.title)」会从食记和配对电脑的标签库移除，已录入的餐食仍保留其营养值。")
            }
        }
    }
}

struct LabelEditor: View {
    @State var entry: FoodLabel
    let partID: UUID?
    @EnvironmentObject private var model: AppModel
    @Environment(\.dismiss) private var dismiss
    @State private var message = ""
    @State private var crop: Data?
    @State private var picked: PhotosPickerItem?
    @State private var source: Data?
    @State private var framing = false
    @State private var showRows = true
    private var evidence: Data? { crop ?? entry.cropHash.flatMap { try? Data(contentsOf: FoodLabel.cropURL($0)) } }
    private func value(_ key: String) -> Binding<Double?> {
        Binding(get: { entry.values[key] }, set: { entry.values[key] = $0 })
    }
    var body: some View {
        NavigationStack {
            Form {
                Section("包装营养表") {
                    if let bytes = evidence, let image = UIImage(data: bytes) {
                        Image(uiImage: image).resizable().scaledToFit().accessibilityLabel("营养表裁图")
                    }
                    if model.images.count > 1 {
                        Menu("从当前餐照框选营养表") {
                            ForEach(model.images.indices, id: \.self) { index in
                                Button("图 \(index + 1)") {
                                    if let original = model.photo(at: index) { source = original; framing = true }
                                }
                            }
                        }
                    } else if let original = model.currentPhoto {
                        Button("从当前餐照框选营养表") { source = original; framing = true }
                    }
                    PhotosPicker("从照片补充裁图", selection: $picked, matching: .images)
                }
                if let rows = entry.rows, !rows.isEmpty {
                    DisclosureGroup("包装原表", isExpanded: $showRows) {
                        Grid(alignment: .leading, horizontalSpacing: 12, verticalSpacing: 8) {
                            GridRow {
                                Text("项目")
                                Text(entry.reference).gridColumnAlignment(.trailing)
                                Text("NRV%").gridColumnAlignment(.trailing)
                            }.font(.caption).foregroundStyle(.secondary)
                            ForEach(Array(rows.enumerated()), id: \.offset) { _, row in
                                GridRow {
                                    Text(row.name)
                                    Text(row.amount.map { [$0.formatted(), row.unit].compactMap { $0 }.joined(separator: " ") } ?? "—")
                                    Text(row.nrv.map { "\($0.formatted())%" } ?? "—")
                                }.accessibilityElement(children: .combine)
                            }
                        }.font(.subheadline).monospacedDigit().accessibilityIdentifier("label-table")
                    }
                }
                Section {
                    TextField("商品名、品牌或口味", text: $entry.name)
                    Picker("表头单位", selection: Binding<LabelBasis?>(get: { entry.basisKnown ? entry.basis : nil }, set: {
                        entry.basisKnown = $0 != nil; if let b = $0 { entry.basis = b }
                    })) {
                        Text("待核对").tag(Optional<LabelBasis>.none)
                        ForEach(LabelBasis.allCases, id: \.self) { Text($0.title).tag(Optional($0)) }
                    }
                    LabeledContent("表头数量") { QuantityField("数量", value: $entry.basisAmount) }
                    if entry.basis != .grams {
                        LabeledContent("该份量实际克数") { QuantityField("待补充", value: $entry.basisGrams) }
                    }
                }
                Section(entry.reference) {
                    Picker("热量单位", selection: $entry.energyUnit) { Text("千焦").tag("kJ"); Text("千卡").tag("kcal") }
                    ForEach(FoodLabel.fields, id: \.0) { key, name in
                        let unit = key == "energy" ? entry.energyUnit : key == "sodium" ? "mg" : "g"
                        LabeledContent("\(name)（\(unit)）") {
                            TextField("未标明", value: value(key), format: .number).keyboardType(.decimalPad).multilineTextAlignment(.trailing)
                        }
                    }
                }
                Section("已知的单个重量") {
                    ForEach(entry.measures.indices, id: \.self) { i in
                        HStack {
                            TextField("单位，如块", text: $entry.measures[i].name)
                            QuantityField("克数", value: $entry.measures[i].grams)
                            Text("克")
                        }
                    }.onDelete { entry.measures.remove(atOffsets: $0) }
                    Button("添加单位") { entry.measures.append(FoodMeasure(name: "", grams: 0)) }
                }
                if !message.isEmpty { Text(message).foregroundStyle(.secondary) }
            }
            .navigationTitle("核对营养表").navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("取消") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) { Button("保存") {
                    entry.measures = entry.measures.map { FoodMeasure(name: $0.name.trimmingCharacters(in: .whitespacesAndNewlines), grams: $0.grams) }
                    guard entry.name.count <= 500, entry.values.values.allSatisfy({ $0.isFinite && $0 >= 0 }), entry.basisAmount.isFinite, entry.basisAmount > 0,
                          entry.basisGrams.map({ $0.isFinite && $0 > 0 }) != false,
                          entry.measures.count <= 64, entry.measures.allSatisfy({ !$0.name.isEmpty && $0.name.count <= 80 && !["克", "g"].contains($0.name.lowercased()) && $0.grams.isFinite && $0.grams > 0 }),
                          Set(entry.measures.map(\.name)).count == entry.measures.count else { message = "请核对数值和单位。"; return }
                    do { try model.saveLabel(entry, for: partID, crop: crop); dismiss() } catch { message = error.localizedDescription }
                } }
            }
            .onChange(of: picked) { _, item in
                Task {
                    do { if let data = try await item?.loadTransferable(type: Data.self) { source = data; framing = true } }
                    catch { message = error.localizedDescription }
                    picked = nil
                }
            }
            .sheet(isPresented: $framing) { if let source { LabelFrame(data: source) { crop = $0; framing = false } } }
        }
    }
}

private struct LabelFrame: View {
    let data: Data
    let done: (Data) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var rect = CGRect.zero
    @State private var message = ""
    var body: some View {
        NavigationStack {
            VStack {
                if let image = UIImage(data: data) {
                    Image(uiImage: image).resizable().scaledToFit().overlay {
                        GeometryReader { geo in
                            let size = geo.size
                            ZStack(alignment: .topLeading) {
                                Color.clear.contentShape(Rectangle())
                                Rectangle().stroke(.white, lineWidth: 3).background(.black.opacity(0.15))
                                    .frame(width: rect.width * size.width, height: rect.height * size.height)
                                    .offset(x: rect.minX * size.width, y: rect.minY * size.height)
                            }.gesture(DragGesture(minimumDistance: 2).onChanged { event in
                                let a = event.startLocation, b = event.location
                                rect = CGRect(x: min(a.x,b.x)/size.width, y: min(a.y,b.y)/size.height,
                                              width: abs(a.x-b.x)/size.width, height: abs(a.y-b.y)/size.height)
                                    .intersection(CGRect(x: 0,y: 0,width: 1,height: 1))
                            })
                        }
                    }
                }
                Text(message.isEmpty ? "从营养表的一角拖到对角。" : message).font(.footnote)
            }.navigationTitle("框选营养表").navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("取消") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) { Button("使用") {
                    do { if let cut = try LabelPhoto.crop(data, box: [rect.minX,rect.minY,rect.width,rect.height], margin: 0) { done(cut) } }
                    catch { message = error.localizedDescription }
                }.disabled(rect.width < 0.02 || rect.height < 0.02) }
            }
        }
    }
}
