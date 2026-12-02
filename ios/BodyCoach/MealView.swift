import SwiftUI

struct MealView: View {
    @EnvironmentObject var model: AppModel
    let capture: () -> Void, pick: () -> Void, progress: () -> Void
    @State private var history = false
    @State private var library = false
    @State private var inspecting: FoodLabel?
    private var m: Meal { model.meal }
    var body: some View {
        NavigationStack {
            List {
                if m.state == .draft {
                    Section {
                        if !model.images.isEmpty {
                            if model.images.count == 1, let img = UIImage(data: model.images[0]) {
                                Image(uiImage: img).resizable().scaledToFit().frame(maxHeight: 205).accessibilityLabel("图 1")
                            } else {
                                ScrollView(.horizontal) {
                                    HStack(alignment: .top, spacing: 8) {
                                        ForEach(Array(model.images.enumerated()), id: \.offset) { index, bytes in
                                            if let thumbnail = UIImage(data: bytes) {
                                                VStack(alignment: .leading, spacing: 4) {
                                                    Image(uiImage: thumbnail).resizable().scaledToFill()
                                                        .frame(width: 100, height: 82).clipped()
                                                        .clipShape(.rect(cornerRadius: 8)).accessibilityHidden(true)
                                                    Text("图 \(index + 1)").font(.caption)
                                                }
                                            }
                                        }
                                    }
                                }.scrollIndicators(.hidden)
                            }
                            TextField(model.images.count == 1 ? "吃法（可选），例如每样吃一半、汤两碗" :
                                      "吃法（可选），例如图 1 餐前、图 2 餐后", text: Binding(
                                get: { m.photoNote ?? "" },
                                set: { value in model.edit { $0.photoNote = String(value.prefix(700)) } }
                            ), axis: .vertical).lineLimit(1...3)
                            if !model.photoStatus.isEmpty { Text(model.photoStatus).font(.footnote).foregroundStyle(.secondary) }
                            ForEach(model.photoLabels.filter { model.sync.labels.find($0.id) != nil }) { label in
                                Button(label.title, systemImage: "list.bullet.rectangle") { inspecting = label }
                            }
                            Button(model.images.count == 1 ? "按吃法添加到这餐" : "识别并添加到这餐",
                                   systemImage: "viewfinder") { model.recognize() }
                            Button("重选照片", action: pick)
                            Button("移除餐照", role: .destructive, action: model.removePhoto)
                        } else {
                            HStack(spacing: 16) {
                                Button(action: capture) {
                                    HStack { Image(systemName: "camera.fill").symbolRenderingMode(.monochrome); Text("拍餐照") }
                                        .foregroundStyle(MealTheme.onAccent).frame(maxWidth: .infinity)
                                }
                                    .buttonStyle(.borderedProminent).accessibilityLabel("拍餐照").accessibilityIdentifier("capture-meal")
                                Button(action: pick) { Label("选照片", systemImage: "photo.on.rectangle").frame(maxWidth: .infinity) }
                                    .buttonStyle(.bordered)
                            }.padding(.vertical, 5)
                        }
                    } footer: { Text("相册最多选 6 张。识别使用你配置的视觉模型，读到的包装营养表会存入标签库。") }
                    Section {
                        DatePicker("用餐日期", selection: Binding(get: { (try? Beijing.start(m.day)) ?? Date() },
                                                               set: { value in model.edit { $0.day = Beijing.day(value) } }), displayedComponents: .date)
                        Picker("餐次", selection: Binding(get: { m.kind }, set: { value in model.edit { $0.kind = value } })) {
                            ForEach(MealKind.allCases, id: \.self) { Text($0.name).tag($0) }
                        }.pickerStyle(.segmented)
                        if m.kind == .snack {
                            Picker("加餐时段", selection: Binding(get: { m.snackTime ?? .noon }, set: { value in model.edit { $0.snackTime = value } })) {
                                ForEach(SnackTime.allCases, id: \.self) { Text($0.name).tag($0) }
                            }.accessibilityIdentifier("snack-time")
                        }
                    }
                    ForEach(m.parts) { part in PortionView(part: part) }
                    Section {
                        Button("添加食物", systemImage: "plus") { model.edit { $0.parts.append(Portion(keyword: "", grams: 100)) } }
                        Button("从营养标签库添加", systemImage: "tag") { library = true }
                    }
                    if !m.parts.isEmpty {
                        Section(m.parts.allSatisfy(\.ready) ? "这餐合计" : "已核对食物小计") {
                            MacroView(total: m.total)
                            Button("核对这餐", systemImage: "list.bullet.clipboard") { model.review() }.disabled(!m.ready)
                        }
                    }
                } else {
                    Section {
                        Label(m.state == .saved ? "已存入训记" : "提交结果待核对", systemImage: m.state == .saved ? "checkmark.circle.fill" : "clock")
                            .font(.title3.weight(.semibold))
                        Text("\(m.day)　\(m.kindName)")
                        ForEach(m.parts) { p in LabeledContent(p.name, value: p.servingText) }
                        MacroView(total: m.total)
                    }
                    Section("来源核对") {
                        Button("查询训记和 Apple 健康", systemImage: "arrow.triangle.2.circlepath") { model.reconcile() }
                        ForEach(Array(model.checked.meals.enumerated()), id: \.offset) { row in Text("训记 · " + row.element) }
                        ForEach(model.auditText, id: \.self) { Text($0).font(.footnote) }
                        if model.auditText.isEmpty { Text("各项营养同步情况待核对。").foregroundStyle(.secondary) }
                    }
                    Section { Button("另记一餐", systemImage: "plus", action: model.fresh) }
                }
                if model.busy { ProgressView(model.activity) }
            }
            .navigationTitle("记餐")
            .toolbar {
                Button("进食进度", systemImage: "chart.bar.xaxis", action: progress)
                Button("历史", systemImage: "clock.arrow.circlepath") { history = true }.disabled(model.busy)
            }
            .disabled(model.busy)
            .sheet(isPresented: $model.preview) { PreviewView().environmentObject(model) }
            .sheet(isPresented: $library) { LabelLibraryView() }
            .sheet(item: $inspecting) { LabelEditor(entry: $0, partID: nil) }
            .sheet(isPresented: $history) {
                NavigationStack {
                    List {
                        if model.shelf.history.isEmpty { Text("过去的餐食和草稿会保存在这里。") }
                        ForEach(model.shelf.history) { entry in
                            Button {
                                model.restore(entry); history = false
                            } label: {
                                VStack(alignment: .leading) {
                                    Text("\(entry.day)　\(entry.kindName)")
                                    Text(entry.parts.isEmpty && entry.photoID != nil ? "餐照草稿" : entry.parts.map(\.name).joined(separator: "、")).font(.caption)
                                }
                            }
                        }
                        if m.state == .draft && (!m.parts.isEmpty || m.photoID != nil) {
                            Button("保留当前草稿，另记一餐") { model.fresh(); history = false }
                        }
                    }.navigationTitle("本机餐食").toolbar { Button("完成") { history = false } }
                }
            }
        }
    }
}
private struct PortionView: View {
    let part: Portion
    @EnvironmentObject var model: AppModel
    @EnvironmentObject var labels: LabelLibrary
    @State private var editingLabel: FoodLabel?
    func bind<T>(_ key: WritableKeyPath<Portion, T>) -> Binding<T> {
        Binding(get: { model.meal.parts.first(where: { $0.id == part.id })?[keyPath: key] ?? part[keyPath: key] },
                set: { val in model.edit { meal in
                    if let i = meal.parts.firstIndex(where: { $0.id == part.id }) { meal.parts[i][keyPath: key] = val }
                } })
    }
    var body: some View {
        Section {
            if let label = part.label {
                Button { editingLabel = label } label: { Label("包装营养表 · " + label.title, systemImage: "tag") }
                if !label.ready { Text("请核对表头、食物名和缺少的数值。").foregroundStyle(.secondary).font(.footnote) }
            } else {
                if let candidates = part.labelCandidates, !candidates.isEmpty {
                    Menu("从同名包装中选择") {
                        ForEach(candidates, id: \.self) { id in
                            if let l = labels.find(id) { Button(l.title + " · " + l.summary) { model.useLabel(l, for: part.id) } }
                        }
                    }
                }
                HStack {
                    TextField("食物名称，例如熟米饭", text: Binding(get: { part.keyword }, set: { value in
                        model.edit { meal in
                            guard let i = meal.parts.firstIndex(where: { $0.id == part.id }) else { return }
                            meal.parts[i].keyword = value; meal.parts[i].choices = []; meal.parts[i].selectedID = ""
                            meal.parts[i].unitName = nil; meal.parts[i].estimatedUnit = nil; meal.parts[i].labelCandidates = nil
                        }
                    }))
                    Button("查找") { model.search(part.id) }.buttonStyle(.bordered)
                }
                if !part.choices.isEmpty {
                    Picker("官方条目", selection: bind(\.selectedID)) {
                        Text("选择相符的食物").tag("")
                        ForEach(part.choices) { food in Text(food.name).tag(food.id) }
                    }
                }
            }
            if part.units.count > 1 {
                Picker("单位", selection: Binding(get: { part.measure.name }, set: { bind(\.unitName).wrappedValue = $0 })) {
                    ForEach(part.units) { unit in Text(unit.name).tag(unit.name) }
                }.accessibilityIdentifier("portion-unit")
            }
            LabeledContent("食用数量（\(part.measure.name)）") {
                QuantityField("数量", value: Binding<Double?>(get: { part.grams > 0 ? part.quantity : nil }, set: { quantity in
                    let grams = (quantity ?? 0) * part.measure.grams
                    bind(\.grams).wrappedValue = grams.isFinite ? grams : 0
                }))
                .id(part.measure.name).multilineTextAlignment(.trailing).accessibilityLabel("食用数量")
            }
            if part.grams == 0 {
                Text("请输入大于 0 的食用数量。").font(.footnote).foregroundStyle(.secondary)
            } else if part.measure.name != "克" {
                Text("1 \(part.measure.name) \(part.estimatedUnit?.name == part.measure.name && part.label?.availableMeasures.contains(part.measure) != true ? "估计" : "折合") \(part.measure.grams.formatted()) 克 · 共 \(part.grams.formatted()) 克").font(.footnote)
            }
            if let n = part.nutrition {
                Text("每 100 克　\(n.cal.formatted(.number.precision(.fractionLength(0...2)))) kcal · 蛋白质 \(n.protein.formatted()) g").font(.footnote)
            }
            if !part.note.isEmpty { Text(part.note).font(.footnote).foregroundStyle(.secondary) }
        } header: {
            HStack {
                Text(part.keyword.isEmpty ? "食物" : part.keyword); Spacer()
                Button("移除", systemImage: "minus.circle") { model.edit { $0.parts.removeAll { $0.id == part.id } } }.labelStyle(.iconOnly)
            }
        }.sheet(item: $editingLabel) { LabelEditor(entry: $0, partID: part.id) }
    }
}

struct QuantityField: View {
    let placeholder: String
    @Binding var value: Double?
    @Environment(\.locale) private var locale
    @FocusState private var focused: Bool
    @State private var typed: String?

    init(_ placeholder: String, value: Binding<Double?>) {
        self.placeholder = placeholder
        _value = value
    }

    init(_ placeholder: String, value: Binding<Double>) {
        self.init(placeholder, value: Binding<Double?>(
            get: { value.wrappedValue > 0 ? value.wrappedValue : nil },
            set: { value.wrappedValue = $0 ?? 0 }
        ))
    }

    static func normalized(_ text: String, decimalSeparator: String) -> String? {
        var result = ""
        for character in text {
            if character == "." || String(character) == decimalSeparator {
                guard !result.contains(".") else { return nil }
                result.append(".")
            } else if let digit = character.wholeNumberValue, (0...9).contains(digit) {
                result.append(String(digit))
            } else { return nil }
        }
        return result
    }

    var body: some View {
        TextField(placeholder, text: Binding(
            get: { typed ?? value.map { $0.formatted(.number.grouping(.never).precision(.fractionLength(0...9)).locale(locale)) } ?? "" },
            set: { newText in
                let text = newText.trimmingCharacters(in: .whitespacesAndNewlines)
                guard let digits = Self.normalized(text, decimalSeparator: locale.decimalSeparator ?? ".") else { return }
                let number = Double(digits)
                guard number?.isFinite ?? true else { return }
                typed = text
                value = number
            }
        ))
        .keyboardType(.decimalPad).focused($focused)
        .onChange(of: focused) { _, now in if !now { typed = nil } }
    }
}

struct MacroView: View {
    let total: Nutrients
    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            Text("\(total.cal, format: .number.precision(.fractionLength(0))) kcal").font(.title2.weight(.semibold)).monospacedDigit()
            Text("蛋白质 \(total.protein, specifier: "%.1f") g   碳水 \(total.carb, specifier: "%.1f") g   脂肪 \(total.fat, specifier: "%.1f") g")
                .font(.subheadline).foregroundStyle(.secondary)
        }.padding(.vertical, 3)
    }
}
private struct PreviewView: View {
    @EnvironmentObject var model: AppModel
    var body: some View {
        NavigationStack {
            List {
                Section("\(model.meal.day)　\(model.meal.kindName)") {
                    ForEach(model.meal.parts) { p in
                        VStack(alignment: .leading, spacing: 4) {
                            LabeledContent(p.name, value: p.servingText)
                            if let l = p.label {
                                Text("包装营养表 · " + l.summary).font(.footnote)
                                if model.sync.labels.binding(l.id, account: model.meal.owner ?? "") == nil {
                                    Text("本次确认将先在训记创建此自定义食物。").font(.footnote)
                                }
                            } else { Text("训记官方食物库").font(.footnote) }
                            if !p.note.isEmpty { Text(p.note).font(.caption) }
                            if let n = p.nutrition?.scaled(p.grams/100) { MacroView(total: n) }
                        }
                    }
                }
                Section("整餐合计") { MacroView(total: model.meal.total) }
                Section("训记当天已有餐食") {
                    if model.checked.meals.isEmpty { Text("此次查询未返回餐食明细。") }
                    ForEach(Array(model.checked.meals.enumerated()), id: \.offset) { x in Text(x.element) }
                }
                Section {
                    Button("确认新增到训记", systemImage: "checkmark.circle.fill") { model.confirm() }
                } footer: { Text("请确认这些食物和份量属于尚待登记的这一餐。") }
            }.navigationTitle("核对餐食").toolbar { Button("返回编辑") { model.preview = false } }
        }
    }
}
