// macOS 窗口。界面用系统自带的 SwiftUI，扫描和删除交给应用包里的 Python 模块 archive_clean。
import AppKit
import SwiftUI

// MARK: - 数据

struct Chat: Decodable, Identifiable, Hashable {
    var id: String
    var title: String
    var source: String
    var updated: String
    var updatedMs: Double
    var archived: Bool
    var inUse: Bool
    var messages: Int
    var checkpoints: Int
    var transcripts: Int
    /// 工作区目录名。空字符串在列表里显示为「无仓库」。
    var workspace: String = ""
}

struct WorkspaceGroup: Identifiable {
    var id: String
    var name: String
    var chats: [Chat]
}

struct ListResponse: Decodable {
    var chats: [Chat]
    var warnings: [String]
    var busy: String
    var activeCount: Int
}

struct CacheTarget: Decodable, Identifiable, Hashable {
    var label: String
    var bytes: Int
    var id: String { label }
}

struct CachePreview: Decodable {
    var wrote: Bool
    var blocked: String
    var busy: String
    var targets: [CacheTarget]
}

struct WriteResponse: Decodable {
    var wrote: Bool
    var blocked: String
    var backupDir: String?
    var deleted: [String]?
    var removedKv: Int?
    var errors: [String]?
}

struct Notice {
    var title: String
    var message: String
}

struct CacheDraft: Identifiable {
    let id = UUID()
    let preview: CachePreview
}

struct SessionFile: Decodable, Identifiable {
    var name: String
    var path: String
    var bytes: Int
    var createdMs: Double
    var updatedMs: Double
    var kind: String
    var id: String { path }
}

struct SubagentInfo: Decodable, Identifiable {
    var id: String
    var title: String
    var bytes: Int
    var createdMs: Double
    var updatedMs: Double
    var messages: Int
    var path: String
}

struct TouchedFile: Decodable, Identifiable {
    var path: String
    var bytes: Int
    var exists: Bool
    var id: String { path }
}

struct SessionDetail: Decodable, Identifiable {
    var id: String
    var title: String
    var source: String
    var archived: Bool
    var inUse: Bool
    var createdMs: Double
    var updatedMs: Double
    var workspace: String
    /// 工作区完整路径。界面上逐条缩短成 ~，再按语言拼接。
    var workspacePaths: [String]
    var messages: Int
    var transcriptLines: Int
    var checkpoints: Int
    var turns: Int
    var prompts: Int
    var blobCount: Int
    var blobBytes: Int
    var subagents: [SubagentInfo]
    var files: [SessionFile]
    var totalBytes: Int
    var touched: [TouchedFile]
    var truncated: Bool
}

enum Theme {
    /// Cursor「邀请」按钮的实色。界面令牌 `--cursor-accent` 是更浅的 #71AEFF，和这个按钮不是同一个颜色。
    static let accent = Color(red: 27.0 / 255, green: 129.0 / 255, blue: 243.0 / 255)
    /// Cursor 的危险色 `--cursor-danger`。禁用时改用更深的字色，避免白字被淡化后消失。
    static let danger = Color(red: 255.0 / 255, green: 97.0 / 255, blue: 97.0 / 255)
    static let dangerInk = Color(red: 158.0 / 255, green: 24.0 / 255, blue: 24.0 / 255)
}

// MARK: - Python

struct PythonOutput: Sendable {
    var status: Int32
    var stdout: String
    var stderr: String
}

enum Parsed<Value> {
    case success(Value)
    case failure(String)
}

enum PythonClient {
    static func run(_ args: [String]) async -> PythonOutput {
        let root = projectRoot()
        return await Task.detached(priority: .userInitiated) {
            blockingRun(args, root: root)
        }.value
    }

    static func decode<T: Decodable>(_ type: T.Type, from output: PythonOutput) -> Parsed<T> {
        let text = output.stdout.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let data = text.data(using: .utf8), !text.isEmpty else {
            return .failure(message(from: output, fallback: L10n.t("没有读到结果。")))
        }
        do {
            return .success(try JSONDecoder().decode(T.self, from: data))
        } catch {
            return .failure(message(from: output, fallback: L10n.t("结果无法解析。")))
        }
    }

    private static func message(from output: PythonOutput, fallback: String) -> String {
        let stderr = output.stderr.trimmingCharacters(in: .whitespacesAndNewlines)
        return stderr.isEmpty ? fallback : stderr
    }

    /// 模块打进 .app 后，挪到「应用程序」里也能找到。旧的开发包仍退回应用旁边的项目目录。
    private static func projectRoot() -> URL {
        let bundle = Bundle.main.bundleURL
        if bundle.pathExtension == "app" {
            let resources = bundle.appendingPathComponent("Contents/Resources", isDirectory: true)
            let packaged = resources.appendingPathComponent("archive_clean", isDirectory: true)
            if FileManager.default.fileExists(atPath: packaged.path) {
                return resources
            }
            return bundle.deletingLastPathComponent()
        }
        return bundle
    }

    /// 把输出写到临时文件，避免管道缓冲区塞满后 Python 和界面互相等待。
    private static func blockingRun(_ args: [String], root: URL) -> PythonOutput {
        let candidates = [
            "/Library/Developer/CommandLineTools/usr/bin/python3",
            "/usr/bin/python3",
            "/opt/homebrew/bin/python3",
        ]
        guard let executable = candidates.first(where: { FileManager.default.isExecutableFile(atPath: $0) }) else {
            return PythonOutput(status: 1, stdout: "", stderr: L10n.t("找不到可用的 Python。"))
        }

        let process = Process()
        process.executableURL = URL(fileURLWithPath: executable)
        process.arguments = args
        process.currentDirectoryURL = root
        var environment = ProcessInfo.processInfo.environment
        environment["PYTHONPATH"] = root.path
        environment["PYTHONUNBUFFERED"] = "1"
        environment["ARCHIVE_CLEAN_LANG"] = Bundle.main.preferredLocalizations.first ?? "zh-Hans"
        process.environment = environment

        let token = UUID().uuidString
        let stdoutURL = FileManager.default.temporaryDirectory.appendingPathComponent("archive-clean-\(token).out")
        let stderrURL = FileManager.default.temporaryDirectory.appendingPathComponent("archive-clean-\(token).err")
        FileManager.default.createFile(atPath: stdoutURL.path, contents: nil)
        FileManager.default.createFile(atPath: stderrURL.path, contents: nil)
        defer {
            try? FileManager.default.removeItem(at: stdoutURL)
            try? FileManager.default.removeItem(at: stderrURL)
        }

        do {
            let stdoutHandle = try FileHandle(forWritingTo: stdoutURL)
            let stderrHandle = try FileHandle(forWritingTo: stderrURL)
            process.standardOutput = stdoutHandle
            process.standardError = stderrHandle
            try process.run()
            process.waitUntilExit()
            try stdoutHandle.close()
            try stderrHandle.close()
            let stdout = String(data: (try? Data(contentsOf: stdoutURL)) ?? Data(), encoding: .utf8) ?? ""
            let stderr = String(data: (try? Data(contentsOf: stderrURL)) ?? Data(), encoding: .utf8) ?? ""
            return PythonOutput(status: process.terminationStatus, stdout: stdout, stderr: stderr)
        } catch {
            return PythonOutput(status: 1, stdout: "", stderr: L10n.t("无法启动 Python。"))
        }
    }
}

// MARK: - 状态

@MainActor
final class CleanerModel: ObservableObject {
    @Published private(set) var chats: [Chat] = []
    /// 准备删除的会话。圆圈、全选和清理面板的条件会改它。
    @Published private(set) var selected: Set<String> = []
    /// 正在查看详情的会话。点标题只会改它，不会勾选删除。
    @Published private(set) var inspectedId: String?
    @Published private(set) var warnings: [String] = []
    @Published private(set) var busy = ""
    /// 当前这一次等待。读取、删除、清理都用它，界面上只有一种遮罩。
    @Published private(set) var loading: LoadingStatus?
    @Published var notice: Notice?
    @Published var cacheDraft: CacheDraft?
    @Published var detail: SessionDetail?

    private var loadToken = 0
    private var detailToken = 0
    private var loadingStack: [LoadingStatus] = []

    var isBusy: Bool { loading != nil }

    var selectedChats: [Chat] {
        chats.filter { selected.contains($0.id) }
    }

    var inspectedChat: Chat? {
        guard let inspectedId else { return nil }
        return chats.first { $0.id == inspectedId }
    }

    func toggle(_ id: String) {
        if selected.contains(id) {
            selected.remove(id)
        } else {
            selected.insert(id)
        }
    }

    /// 按清理面板的天数和范围重新勾选。会替换当前勾选。
    func applyCleanup(days: Int, scope: CleanupScope) {
        let cutoff = Date().timeIntervalSince1970 * 1000 - Double(days) * 86_400_000
        selected = Set(chats.filter { chat in
            guard chat.updatedMs > 0, chat.updatedMs < cutoff else { return false }
            switch scope {
            case .archived:
                return chat.archived
            case .all:
                return true
            case .closed:
                return !chat.inUse
            }
        }.map(\.id))
    }

    /// 把当前列表里的会话并进勾选。筛掉的已勾选项保持不动。
    func select(_ ids: [String]) {
        let known = Set(chats.map(\.id))
        selected.formUnion(ids.filter { known.contains($0) })
    }

    func deselect(_ ids: [String]) {
        selected.subtract(ids)
    }

    func clearSelection() {
        selected = []
    }

    func inspect(_ id: String) {
        inspectedId = id
    }

    func clearInspect() {
        inspectedId = nil
        detail = nil
    }

    /// 外层已经在等待时不再换文案，避免删除过程中刷新把提示改掉。
    private func pushLoading(_ status: LoadingStatus) -> Bool {
        let nested = !loadingStack.isEmpty
        if !nested {
            loadingStack.append(status)
            loading = status
        }
        return !nested
    }

    private func popLoading(_ owned: Bool) {
        guard owned, !loadingStack.isEmpty else { return }
        loadingStack.removeLast()
        loading = loadingStack.last
    }

    func reload() async {
        loadToken += 1
        let token = loadToken
        let owned = pushLoading(LoadingStatus(title: L10n.t("正在读取会话")))
        defer { popLoading(owned) }
        let output = await PythonClient.run(["-m", "archive_clean", "list", "--json"])
        guard token == loadToken else { return }
        switch PythonClient.decode(ListResponse.self, from: output) {
        case .failure(let message):
            notice = Notice(title: L10n.t("无法读取会话"), message: message)
        case .success(let response):
            if output.status != 0 && response.chats.isEmpty {
                let stderr = output.stderr.trimmingCharacters(in: .whitespacesAndNewlines)
                notice = Notice(title: L10n.t("无法读取会话"), message: stderr.isEmpty ? L10n.t("无法读取会话。") : stderr)
            }
            chats = response.chats
            warnings = response.warnings
            busy = response.busy
            if let current = inspectedId, !response.chats.contains(where: { $0.id == current }) {
                inspectedId = nil
            }
        }
        await loadDetail()
    }

    func loadDetail() async {
        guard let id = inspectedId, chats.contains(where: { $0.id == id }) else {
            detailToken += 1
            detail = nil
            return
        }
        if detail?.id != id {
            detail = nil
        }
        detailToken += 1
        let token = detailToken
        let owned = pushLoading(LoadingStatus(title: L10n.t("正在读取详情")))
        defer { popLoading(owned) }
        let output = await PythonClient.run(["-m", "archive_clean", "detail", "--id", id, "--json"])
        guard token == detailToken else { return }
        switch PythonClient.decode(SessionDetail.self, from: output) {
        case .failure(let message):
            detail = nil
            notice = Notice(title: L10n.t("无法读取详情"), message: message)
        case .success(let value):
            detail = value
        }
    }

    func prepareCaches() async {
        if !busy.isEmpty {
            notice = Notice(title: L10n.t("暂时不能清理"), message: busy)
            return
        }
        guard !isBusy else { return }
        let owned = pushLoading(LoadingStatus(title: L10n.t("正在读取缓存")))
        let output = await PythonClient.run(["-m", "archive_clean", "caches", "--json"])
        popLoading(owned)
        switch PythonClient.decode(CachePreview.self, from: output) {
        case .failure(let message):
            notice = Notice(title: L10n.t("无法读取缓存"), message: message)
        case .success(let preview):
            if !preview.busy.isEmpty {
                busy = preview.busy
                notice = Notice(title: L10n.t("暂时不能清理"), message: preview.busy)
                return
            }
            cacheDraft = CacheDraft(preview: preview)
        }
    }

    func cleanCaches() async {
        guard !isBusy else { return }
        let owned = pushLoading(LoadingStatus(title: L10n.t("正在清理"), hint: L10n.t("请稍候")))
        defer { popLoading(owned) }
        let output = await PythonClient.run(["-m", "archive_clean", "caches", "--yes", "--json"])
        let outcome = Self.outcome(
            from: output,
            doneTitle: L10n.t("清理完成"),
            emptyTitle: L10n.t("没有清理"),
            doneLine: L10n.t("缓存已清理。")
        )
        cacheDraft = nil
        await reload()
        if case .success(let response) = PythonClient.decode(WriteResponse.self, from: output),
           response.wrote,
           let removed = response.removedKv,
           removed > 0 {
            notice = Notice(
                title: outcome.title,
                message: outcome.message + "\n" + L10n.t("已清掉 %lld 条无主会话记录。", Int64(removed))
            )
        } else {
            notice = outcome
        }
    }

    func deleteSelected(vacuum: Bool) async {
        await deleteIds(selectedChats.map(\.id), vacuum: vacuum)
    }

    /// 删除指定会话。详情页上的「删除此会话」只传当前这一条，不带动其他勾选。
    func deleteIds(_ ids: [String], vacuum: Bool) async {
        guard !ids.isEmpty, !isBusy else { return }
        if !busy.isEmpty {
            notice = Notice(title: L10n.t("暂时不能删除"), message: busy)
            return
        }
        let owned = pushLoading(LoadingStatus(
            title: L10n.t("正在删除"),
            hint: L10n.t("请稍候，完成前不能操作其他会话")
        ))
        defer { popLoading(owned) }
        var args = ["-m", "archive_clean", "delete", "--yes", "--no-backup", "--json"]
        if vacuum {
            args.append("--vacuum")
        }
        for id in ids {
            args.append("--id")
            args.append(id)
        }
        let output = await PythonClient.run(args)
        let deletedCount = Self.deletedCount(from: output, fallback: ids.count)
        let outcome = Self.outcome(
            from: output,
            doneTitle: L10n.t("删除完成"),
            emptyTitle: L10n.t("没有删除"),
            doneLine: L10n.t("已删除 %lld 条。", Int64(deletedCount))
        )
        await reload()
        notice = outcome
    }

    private static func deletedCount(from output: PythonOutput, fallback: Int) -> Int {
        guard case .success(let response) = PythonClient.decode(WriteResponse.self, from: output) else {
            return fallback
        }
        return response.deleted?.count ?? fallback
    }

    private static func outcome(from output: PythonOutput, doneTitle: String, emptyTitle: String, doneLine: String) -> Notice {
        switch PythonClient.decode(WriteResponse.self, from: output) {
        case .failure(let message):
            return Notice(title: emptyTitle, message: message)
        case .success(let response):
            if !response.wrote {
                let reason = response.blocked.trimmingCharacters(in: CharacterSet.whitespacesAndNewlines)
                return Notice(title: emptyTitle, message: reason.isEmpty ? L10n.t("没有写入。") : reason)
            }
            var lines = [doneLine]
            if let backup = response.backupDir?.trimmingCharacters(in: CharacterSet.whitespacesAndNewlines), !backup.isEmpty {
                lines.append(L10n.t("备份：%@", backup))
            }
            if let errors = response.errors, !errors.isEmpty {
                lines.append(contentsOf: errors)
            }
            return Notice(title: doneTitle, message: lines.joined(separator: "\n"))
        }
    }
}

// MARK: - 入口

final class AppDelegate: NSObject, NSApplicationDelegate {
    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.activate()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        true
    }
}

@main
struct ArchiveCleanerApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate

    var body: some Scene {
        Window("Archive Clean", id: "main") {
            ContentView()
                .tint(Theme.accent)
        }
        .defaultSize(width: 1120, height: 720)
        .defaultPosition(.center)
        .windowResizability(.contentMinSize)
        .windowToolbarStyle(.unified(showsTitle: false))
        .commands {
            CommandGroup(replacing: .newItem) {}
        }
    }
}

/// 列表按会话库是否仍被打开来筛。不影响勾选。
enum OpenFilter: CaseIterable, Identifiable {
    case all
    case onlyOpen
    case hideOpen

    var id: Self { self }

    var title: String {
        switch self {
        case .all:
            return L10n.t("全部")
        case .onlyOpen:
            return L10n.t("只看仍打开")
        case .hideOpen:
            return L10n.t("隐藏仍打开")
        }
    }
}

/// 清理面板里「删哪些会话」的范围。天数另外计算，三种范围都要同时满足。
enum CleanupScope: CaseIterable, Identifiable {
    case archived
    case all
    case closed

    var id: Self { self }

    var title: String {
        switch self {
        case .archived:
            return L10n.t("已归档")
        case .all:
            return L10n.t("全部会话")
        case .closed:
            return L10n.t("排除仍打开")
        }
    }

    var detail: String {
        switch self {
        case .archived:
            return L10n.t("只包含已经归档的会话")
        case .all:
            return L10n.t("归档和未归档都包含")
        case .closed:
            return L10n.t("会话库正被打开的不包含")
        }
    }
}

/// 读取、删除、清理共用的等待文案。
struct LoadingStatus: Equatable {
    var title: String
    var hint: String = ""
}

/// 全应用只有这一种等待样式：正中圆角方块，里面是转圈和说明。
struct LoadingCover: View {
    var title: String
    var hint: String = ""

    var body: some View {
        ZStack {
            Color.black.opacity(0.28)
                .ignoresSafeArea()
            VStack(spacing: 14) {
                ProgressView()
                    .controlSize(.large)
                    .scaleEffect(1.7)
                    .frame(width: 64, height: 64)
                Text(title)
                    .font(.body.weight(.semibold))
                if !hint.isEmpty {
                    Text(hint)
                        .font(.callout)
                        .foregroundStyle(.secondary)
                        .multilineTextAlignment(.center)
                        .frame(width: 148)
                }
            }
            .frame(width: 220, height: 220)
            .background(
                RoundedRectangle(cornerRadius: 36, style: .continuous)
                    .fill(Color(nsColor: .windowBackgroundColor))
                    .shadow(color: .black.opacity(0.22), radius: 28, y: 12)
            )
            .overlay(
                RoundedRectangle(cornerRadius: 36, style: .continuous)
                    .strokeBorder(Color.primary.opacity(0.08), lineWidth: 1)
            )
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .contentShape(Rectangle())
    }
}

// MARK: - 主界面

struct ContentView: View {
    @StateObject private var model = CleanerModel()
    @State private var daysText = "7"
    @State private var cleanupScope = CleanupScope.archived
    @State private var vacuum = false
    @State private var confirmDelete = false
    @State private var showArchivedOnly = false
    @State private var openFilter = OpenFilter.all
    @State private var oldestFirst = true
    @State private var filterPresented = false
    @State private var filterIconHovered = false

    var body: some View {
        HStack(spacing: 0) {
            sidebar
                .frame(minWidth: 460, idealWidth: 580, maxWidth: 680)
                .frame(maxHeight: .infinity)
            Divider()
            detail
                .frame(minWidth: 380, maxWidth: .infinity, maxHeight: .infinity)
                .layoutPriority(1)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .frame(minWidth: 980, minHeight: 640)
        .overlayPreferenceValue(FilterAnchorKey.self) { anchor in
            filterOverlay(anchor)
        }
        .overlay {
            if let status = model.loading, model.cacheDraft == nil {
                LoadingCover(title: status.title, hint: status.hint)
            }
        }
        .toolbar {
            // 留出标题栏高度，避免内容挤进交通灯。按钮放在列表上方。
            ToolbarItem(placement: .principal) {
                Color.clear.frame(width: 1, height: 1)
            }
        }
        .toolbarBackground(.visible, for: .windowToolbar)
        .task {
            await model.reload()
            applyCleanup()
        }
        .onChange(of: model.inspectedId) { _, _ in
            Task { await model.loadDetail() }
        }
        .onChange(of: parsedDays) { _, _ in
            applyCleanup()
        }
        .onChange(of: cleanupScope) { _, _ in
            applyCleanup()
        }
        .onChange(of: model.chats) { _, _ in
            applyCleanup()
        }
        .sheet(item: $model.cacheDraft) { draft in
            CacheSheet(
                preview: draft.preview,
                isWorking: model.isBusy,
                onCancel: { model.cacheDraft = nil },
                onClean: { Task { await model.cleanCaches() } }
            )
            .interactiveDismissDisabled(model.isBusy)
        }
        .alert(model.notice?.title ?? "", isPresented: noticePresented) {
            Button(L10n.t("好"), role: .cancel) {}
        } message: {
            Text(model.notice?.message ?? "")
        }
    }

    private var noticePresented: Binding<Bool> {
        Binding(
            get: { model.notice != nil },
            set: { shown in
                if !shown {
                    model.notice = nil
                }
            }
        )
    }

    private var sidebar: some View {
        VStack(spacing: 0) {
            controls
            Divider()
            sessionList
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        .background(Color(nsColor: .controlBackgroundColor))
    }

    private var controls: some View {
        VStack(alignment: .leading, spacing: 8) {
            listHeader

            ForEach(model.warnings, id: \.self) { warning in
                StatusBanner(text: warning, symbol: "exclamationmark.octagon.fill", tint: .orange)
            }
        }
        .padding(16)
    }

    /// 列表头只保留条数、刷新和筛选。按什么删放到右侧清理面板。
    private var listHeader: some View {
        HStack(spacing: 8) {
            Text(countLine)
                .lineLimit(1)
                .font(.callout)
                .foregroundStyle(.secondary)
                .monospacedDigit()
            Spacer(minLength: 8)
            listActionButton(
                title: L10n.t("刷新"),
                symbol: "arrow.clockwise",
                help: L10n.t("重新读取会话")
            ) {
                Task {
                    await model.reload()
                    applyCleanup()
                }
            }
            .keyboardShortcut("r", modifiers: .command)
            filterButton
        }
    }

    private func applyCleanup() {
        model.applyCleanup(days: parsedDays, scope: cleanupScope)
    }

    /// 列表级操作。放在条数旁边，不放进标题栏。
    private func listActionButton(
        title: String,
        symbol: String,
        help: String,
        action: @escaping () -> Void
    ) -> some View {
        Button(action: action) {
            Label(title, systemImage: symbol)
                .labelStyle(.titleAndIcon)
                .font(.callout)
                .foregroundStyle(.primary)
                .padding(.horizontal, 10)
                .padding(.vertical, 5)
                .background(
                    RoundedRectangle(cornerRadius: 7, style: .continuous)
                        .fill(Color.primary.opacity(0.06))
                )
        }
        .buttonStyle(.plain)
        .disabled(model.isBusy)
        .help(Text(help))
    }

    private var filterButton: some View {
        Button {
            filterPresented.toggle()
        } label: {
            Image(systemName: "line.3.horizontal.decrease")
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(listNarrowed ? Theme.accent : Color.secondary)
                .frame(width: 28, height: 28)
                .background(
                    RoundedRectangle(cornerRadius: 6, style: .continuous)
                        .fill(filterPresented || filterIconHovered ? Color.primary.opacity(0.08) : Color.clear)
                )
                .contentShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
        }
        .buttonStyle(.plain)
        .disabled(model.chats.isEmpty)
        .onHover { filterIconHovered = $0 }
        .anchorPreference(key: FilterAnchorKey.self, value: .bounds) { $0 }
        .accessibilityLabel(Text(L10n.t("筛选，%@", filterSummary)))
        .help(Text(L10n.t("筛选和排序")))
    }

    @ViewBuilder
    private func filterOverlay(_ anchor: Anchor<CGRect>?) -> some View {
        GeometryReader { proxy in
            if filterPresented, let anchor {
                let frame = proxy[anchor]
                let origin = filterMenuOrigin(frame, in: proxy.size)
                ZStack(alignment: .topLeading) {
                    Color.black.opacity(0.001)
                        .frame(width: proxy.size.width, height: proxy.size.height)
                        .contentShape(Rectangle())
                        .onTapGesture { filterPresented = false }
                    FilterMenu(
                        showArchivedOnly: $showArchivedOnly,
                        openFilter: $openFilter,
                        oldestFirst: $oldestFirst
                    )
                    .offset(x: origin.x, y: origin.y)
                }
                .background(
                    Button("") { filterPresented = false }
                        .keyboardShortcut(.cancelAction)
                        .frame(width: 0, height: 0)
                        .opacity(0)
                        .accessibilityHidden(true)
                )
            }
        }
        .allowsHitTesting(filterPresented)
    }

    /// 菜单靠图标右下角展开，避免贴出窗口。
    private func filterMenuOrigin(_ anchor: CGRect, in size: CGSize) -> CGPoint {
        let width: CGFloat = 236
        let x = min(max(8, anchor.maxX - width), max(8, size.width - width - 8))
        let y = min(anchor.maxY + 6, max(8, size.height - 160))
        return CGPoint(x: x, y: y)
    }

    private var sessionList: some View {
        VStack(spacing: 0) {
            if !model.chats.isEmpty {
                selectionBar
            }
            sessionScroll
        }
    }

    /// 列表头上的勾选框。未选时只表示全选；选中后才出现数量和取消。
    private var selectionBar: some View {
        HStack(spacing: 4) {
            Button(action: toggleDisplayedSelection) {
                Image(systemName: selectionSymbol)
                    .font(.system(size: 18))
                    .foregroundStyle(displayedSelection == .none ? Color.secondary.opacity(0.45) : Theme.accent)
                    .frame(width: 28, height: 28)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(displayedChats.isEmpty)
            .accessibilityLabel(selectionAccessibility)

            if model.selected.isEmpty {
                Text(L10n.t("全选"))
                    .font(.callout)
                    .foregroundStyle(.secondary)
                Spacer(minLength: 8)
            } else {
                Text(selectedSummary)
                    .font(.callout.weight(.medium))
                    .lineLimit(1)
                Spacer(minLength: 8)
                Button(L10n.t("取消选择")) {
                    model.clearSelection()
                }
                .buttonStyle(.plain)
                .font(.callout)
                .foregroundStyle(Theme.accent)
            }
        }
        .padding(.leading, 16)
        .padding(.trailing, 16)
        .padding(.vertical, 4)
        .background(model.selected.isEmpty ? Color.clear : Theme.accent.opacity(0.06))
    }

    private enum DisplayedSelection {
        case none
        case partial
        case all
    }

    private var displayedSelection: DisplayedSelection {
        let shown = Set(displayedChats.map(\.id))
        let picked = model.selected.intersection(shown).count
        if displayedChats.isEmpty || picked == 0 {
            return .none
        }
        if picked == displayedChats.count {
            return .all
        }
        return .partial
    }

    private var selectionSymbol: String {
        switch displayedSelection {
        case .none:
            return "circle"
        case .partial:
            return "minus.circle.fill"
        case .all:
            return "checkmark.circle.fill"
        }
    }

    private var selectionAccessibility: String {
        switch displayedSelection {
        case .none:
            return L10n.t("全选当前列表")
        case .partial:
            return L10n.t("已选部分，点按后全选当前列表")
        case .all:
            return L10n.t("取消当前列表的全选")
        }
    }

    private var selectedSummary: String {
        let shown = Set(displayedChats.map(\.id))
        let hidden = model.selected.subtracting(shown).count
        if hidden > 0 {
            return L10n.t("已选 %lld 条 · %lld 条不在列表中", Int64(model.selected.count), Int64(hidden))
        }
        return L10n.t("已选 %lld 条", Int64(model.selected.count))
    }

    private func toggleDisplayedSelection() {
        let ids = displayedChats.map(\.id)
        if displayedSelection == .all {
            model.deselect(ids)
        } else {
            model.select(ids)
        }
    }

    private var sessionScroll: some View {
        ScrollView {
            if model.loading != nil && model.chats.isEmpty {
                Color.clear
                    .frame(maxWidth: .infinity, minHeight: 240)
            } else if model.chats.isEmpty {
                ContentUnavailableView {
                    Label(L10n.t("没有会话"), systemImage: "tray")
                } description: {
                    Text(L10n.t("这台机器上还没有可清理的本地会话。"))
                }
                .padding(.top, 28)
            } else if displayedChats.isEmpty {
                ContentUnavailableView {
                    Label(L10n.t("没有符合筛选的会话"), systemImage: "line.3.horizontal.decrease.circle")
                } description: {
                    Text(L10n.t("调整筛选后会重新列出。"))
                }
                .padding(.top, 28)
            } else {
                LazyVStack(alignment: .leading, spacing: 2) {
                    Text(L10n.t("工作区"))
                        .font(.system(size: 13, weight: .medium))
                        .foregroundStyle(.secondary)
                        .padding(.horizontal, 8)
                        .padding(.top, 4)
                        .padding(.bottom, 6)
                    ForEach(workspaceGroups) { group in
                        HStack(spacing: 8) {
                            Image(systemName: "folder")
                                .font(.system(size: 14))
                                .foregroundStyle(.secondary)
                                .frame(width: 18)
                            Text(group.name)
                                .font(.callout)
                                .lineLimit(1)
                            Spacer(minLength: 8)
                        }
                        .padding(.horizontal, 8)
                        .padding(.vertical, 5)
                        ForEach(group.chats) { chat in
                            ChatRow(
                                chat: chat,
                                checked: model.selected.contains(chat.id),
                                inspected: model.inspectedId == chat.id,
                                onToggle: { model.toggle(chat.id) },
                                onInspect: { model.inspect(chat.id) }
                            )
                            .padding(.leading, 22)
                        }
                    }
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 8)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private var detail: some View {
        DetailPane(
            model: model,
            daysText: $daysText,
            days: daysBinding,
            cleanupScope: $cleanupScope,
            vacuum: $vacuum,
            confirmDelete: $confirmDelete,
            hiddenSelectedCount: hiddenSelectedCount
        )
    }

    /// 按工作区分组。组的顺序跟 Cursor 一样，最近有更新的工作区在上面。组内仍按当前排序。
    private var workspaceGroups: [WorkspaceGroup] {
        var buckets: [String: [Chat]] = [:]
        for chat in displayedChats {
            let name = chat.workspace.isEmpty ? L10n.t("无仓库") : chat.workspace
            buckets[name, default: []].append(chat)
        }
        return buckets.map { WorkspaceGroup(id: $0.key, name: $0.key, chats: $0.value) }
            .sorted { lhs, rhs in
                let left = lhs.chats.map(\.updatedMs).max() ?? 0
                let right = rhs.chats.map(\.updatedMs).max() ?? 0
                if left != right {
                    return left > right
                }
                return lhs.name.localizedStandardCompare(rhs.name) == .orderedAscending
            }
    }

    /// 筛选和排序只影响列表上看得到哪些。勾选由清理面板和圆圈决定。
    private var displayedChats: [Chat] {
        model.chats
            .filter { chat in
                if showArchivedOnly && !chat.archived {
                    return false
                }
                switch openFilter {
                case .all:
                    return true
                case .onlyOpen:
                    return chat.inUse
                case .hideOpen:
                    return !chat.inUse
                }
            }
            .sorted(by: chatIsBefore)
    }

    private func chatIsBefore(_ lhs: Chat, _ rhs: Chat) -> Bool {
        let leftKnown = lhs.updatedMs > 0
        let rightKnown = rhs.updatedMs > 0
        if leftKnown != rightKnown {
            return leftKnown
        }
        if leftKnown && lhs.updatedMs != rhs.updatedMs {
            return oldestFirst ? lhs.updatedMs < rhs.updatedMs : lhs.updatedMs > rhs.updatedMs
        }
        return lhs.title.localizedStandardCompare(rhs.title) == .orderedAscending
    }

    private var listNarrowed: Bool {
        showArchivedOnly || openFilter != .all
    }

    private var filterSummary: String {
        var parts: [String] = []
        if showArchivedOnly {
            parts.append(L10n.t("已归档"))
        }
        switch openFilter {
        case .all:
            break
        case .onlyOpen:
            parts.append(L10n.t("仍打开"))
        case .hideOpen:
            parts.append(L10n.t("隐藏仍打开"))
        }
        parts.append(oldestFirst ? L10n.t("最久未更新") : L10n.t("最近更新"))
        return parts.joined(separator: " · ")
    }

    private var countLine: String {
        if displayedChats.count == model.chats.count {
            return L10n.t("共 %lld 条", Int64(model.chats.count))
        }
        return L10n.t("显示 %lld / %lld 条", Int64(displayedChats.count), Int64(model.chats.count))
    }

    private var parsedDays: Int {
        let value = Int(daysText.trimmingCharacters(in: .whitespacesAndNewlines)) ?? 7
        // 0 会把所有有更新时间的会话都当成“超过 0 天”。最少按 1 天。
        return min(3650, max(1, value))
    }

    private var hiddenSelectedCount: Int {
        let shown = Set(displayedChats.map(\.id))
        return model.selected.subtracting(shown).count
    }

    private var daysBinding: Binding<Int> {
        Binding(
            get: { parsedDays },
            set: { daysText = String($0) }
        )
    }

}

private struct FilterAnchorKey: PreferenceKey {
    static var defaultValue: Anchor<CGRect>? = nil

    static func reduce(value: inout Anchor<CGRect>?, nextValue: () -> Anchor<CGRect>?) {
        value = nextValue() ?? value
    }
}

private enum FilterBranch {
    case sort
    case library
}

/// Cursor 侧边栏那种浮层菜单：主项在左，子菜单从右侧展开。
private struct FilterMenu: View {
    @Binding var showArchivedOnly: Bool
    @Binding var openFilter: OpenFilter
    @Binding var oldestFirst: Bool
    @State private var branch: FilterBranch?
    @State private var closeToken = 0

    var body: some View {
        HStack(alignment: .top, spacing: 0) {
            menuPanel {
                menuRow(L10n.t("排序"), value: oldestFirst ? L10n.t("最久未更新") : L10n.t("最近更新"), chevron: true, highlighted: branch == .sort) {
                    branch = .sort
                } onHover: { hovering in
                    if hovering {
                        show(.sort)
                    }
                }
                menuRow(L10n.t("会话库"), value: openFilter.title, chevron: true, highlighted: branch == .library) {
                    branch = .library
                } onHover: { hovering in
                    if hovering {
                        show(.library)
                    }
                }
                Divider()
                    .padding(.horizontal, 8)
                    .padding(.vertical, 4)
                menuRow(L10n.t("已归档"), checked: showArchivedOnly) {
                    showArchivedOnly.toggle()
                } onHover: { hovering in
                    if hovering {
                        show(nil)
                    }
                }
            }
            .frame(width: 236)

            if let branch {
                menuPanel {
                    switch branch {
                    case .sort:
                        menuRow(L10n.t("最久未更新在前"), checked: oldestFirst) {
                            oldestFirst = true
                        }
                        menuRow(L10n.t("最近更新在前"), checked: !oldestFirst) {
                            oldestFirst = false
                        }
                    case .library:
                        ForEach(OpenFilter.allCases) { item in
                            menuRow(item.title, checked: openFilter == item) {
                                openFilter = item
                            }
                        }
                    }
                }
                .frame(width: 188)
                .padding(.top, branch == .sort ? 0 : 30)
                .padding(.leading, 10)
                .background(Color.white.opacity(0.001))
                .padding(.leading, -10)
                .transition(.opacity)
            }
        }
        .onHover { hovering in
            if hovering {
                closeToken += 1
            } else {
                scheduleClose()
            }
        }
        .animation(.easeOut(duration: 0.12), value: branch)
    }

    private func show(_ next: FilterBranch?) {
        closeToken += 1
        branch = next
    }

    private func scheduleClose() {
        closeToken += 1
        let token = closeToken
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.16) {
            if token == closeToken {
                branch = nil
            }
        }
    }

    private func menuPanel<Content: View>(@ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            content()
        }
        .padding(6)
        .background(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .fill(Color(nsColor: .windowBackgroundColor))
                .shadow(color: Color.black.opacity(0.16), radius: 18, y: 8)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .strokeBorder(Color.primary.opacity(0.08), lineWidth: 1)
        )
    }

    private func menuRow(
        _ title: String,
        value: String? = nil,
        chevron: Bool = false,
        checked: Bool = false,
        highlighted: Bool = false,
        action: @escaping () -> Void,
        onHover: ((Bool) -> Void)? = nil
    ) -> some View {
        CursorMenuRow(
            title: title,
            value: value,
            chevron: chevron,
            checked: checked,
            highlighted: highlighted,
            action: action,
            onHover: onHover
        )
    }
}

private struct CursorMenuRow: View {
    let title: String
    var value: String?
    var chevron = false
    var checked = false
    var highlighted = false
    let action: () -> Void
    var onHover: ((Bool) -> Void)?
    @State private var hovered = false

    var body: some View {
        Button(action: action) {
            HStack(spacing: 8) {
                Image(systemName: "checkmark")
                    .font(.system(size: 11, weight: .semibold))
                    .opacity(checked ? 1 : 0)
                    .frame(width: 12)
                    .accessibilityHidden(true)
                Text(title)
                    .font(.system(size: 13))
                    .foregroundStyle(.primary)
                    .lineLimit(1)
                Spacer(minLength: 12)
                if let value {
                    Text(value)
                        .font(.system(size: 13))
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                }
                if chevron {
                    Image(systemName: "chevron.right")
                        .font(.system(size: 9, weight: .semibold))
                        .foregroundStyle(.tertiary)
                        .frame(width: 10)
                }
            }
            .padding(.leading, 8)
            .padding(.trailing, 10)
            .frame(maxWidth: .infinity, minHeight: 28, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: 6, style: .continuous)
                    .fill(hovered || highlighted ? Color.primary.opacity(0.06) : Color.clear)
            )
            .contentShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
        }
        .buttonStyle(.plain)
        .onHover { hovering in
            hovered = hovering
            onHover?(hovering)
        }
        .accessibilityLabel(accessibilityText)
        .accessibilityAddTraits(checked ? .isSelected : [])
    }

    private var accessibilityText: String {
        if let value {
            return L10n.t("%1$@，%2$@", title, value)
        }
        return checked ? L10n.t("%@，已开启", title) : title
    }
}

// MARK: - 会话行

struct ChatRow: View {
    let chat: Chat
    let checked: Bool
    let inspected: Bool
    let onToggle: () -> Void
    let onInspect: () -> Void
    @State private var hovered = false

    var body: some View {
        HStack(alignment: .center, spacing: 4) {
            Button(action: onToggle) {
                Image(systemName: checked ? "checkmark.circle.fill" : "circle")
                    .font(.system(size: 18))
                    .foregroundStyle(checked ? Theme.accent : Color.secondary.opacity(hovered ? 0.85 : 0.4))
                    .frame(width: 28, height: 28)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel(Text(checked ? L10n.t("取消勾选 %@", localizedTitle(chat.title)) : L10n.t("勾选 %@", localizedTitle(chat.title))))

            Button(action: onInspect) {
                HStack(alignment: .center, spacing: 12) {
                    Text(localizedTitle(chat.title))
                        .font(.body)
                        .foregroundStyle(.primary)
                        .lineLimit(1)
                    Spacer(minLength: 12)
                    Text(chat.relativeTime)
                        .font(.callout)
                        .foregroundStyle(.secondary)
                        .monospacedDigit()
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel(Text(L10n.t("查看 %@，%@", localizedTitle(chat.title), chat.relativeTime)))
        }
        .padding(.leading, 6)
        .padding(.trailing, 10)
        .padding(.vertical, 4)
        .background(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .fill(rowFill)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .strokeBorder(inspected ? Theme.accent : Color.clear, lineWidth: 1.5)
        )
        .onHover { hovered = $0 }
        .animation(.easeOut(duration: 0.12), value: hovered)
        .animation(.easeOut(duration: 0.12), value: checked)
        .animation(.easeOut(duration: 0.12), value: inspected)
    }

    private var rowFill: Color {
        if checked {
            return Theme.accent.opacity(hovered ? 0.18 : 0.12)
        }
        if inspected || hovered {
            return Color.primary.opacity(inspected ? 0.06 : 0.05)
        }
        return .clear
    }
}

extension Chat {
    /// 和 Cursor 侧边栏一样的相对时间：1m、18h、3d。
    var relativeTime: String {
        relativeAge(updatedMs)
    }
}

func relativeAge(_ updatedMs: Double) -> String {
    guard updatedMs > 0 else { return "—" }
    let seconds = max(0, Date().timeIntervalSince1970 - updatedMs / 1000)
    if seconds < 60 {
        return "<1m"
    }
    let minutes = Int(seconds / 60)
    if minutes < 60 {
        return "\(minutes)m"
    }
    let hours = Int(seconds / 3600)
    if hours < 24 {
        return "\(hours)h"
    }
    let days = Int(seconds / 86_400)
    if days < 7 {
        return "\(days)d"
    }
    let weeks = days / 7
    if weeks < 5 {
        return "\(weeks)w"
    }
    let months = days / 30
    if months < 12 {
        return "\(months)mo"
    }
    return "\(days / 365)y"
}

func clockText(_ ms: Double) -> String {
    guard ms > 0 else { return "—" }
    let formatter = DateFormatter()
    formatter.locale = Locale.current
    formatter.setLocalizedDateFormatFromTemplate("yMMMdHm")
    return formatter.string(from: Date(timeIntervalSince1970: ms / 1000))
}

/// 列表和详情里的占位标题。用户自己写的标题保持原样。
func localizedTitle(_ title: String) -> String {
    let trimmed = title.trimmingCharacters(in: .whitespacesAndNewlines)
    if trimmed.isEmpty {
        return L10n.t("未命名会话")
    }
    switch trimmed {
    case "未命名会话", "子会话":
        return L10n.t(trimmed)
    case "子代理":
        return L10n.t("单个子代理")
    default:
        return trimmed
    }
}

func localizedSource(_ source: String) -> String {
    switch source {
    case "桌面会话", "旧聊天库":
        return L10n.t(source)
    default:
        return source
    }
}

func localizedKind(_ kind: String) -> String {
    switch kind {
    case "会话数据", "子代理", "转录", "工具输出", "附件", "其他":
        return L10n.t(kind)
    default:
        return kind
    }
}

func byteText(_ bytes: Int) -> String {
    ByteCountFormatter.string(fromByteCount: Int64(bytes), countStyle: .file)
}

func localizedPathList(_ paths: [String]) -> String {
    let separator = Bundle.main.preferredLocalizations.first == "zh-Hans" ? "、" : ", "
    return paths.map(homePath).joined(separator: separator)
}

func homePath(_ path: String) -> String {
    let home = FileManager.default.homeDirectoryForCurrentUser.path
    if path == home {
        return "~"
    }
    let prefix = home + "/"
    if path.hasPrefix(prefix) {
        return "~/" + path.dropFirst(prefix.count)
    }
    return path
}

struct StatusBanner: View {
    let text: String
    let symbol: String
    let tint: Color

    var body: some View {
        HStack(alignment: .top, spacing: 8) {
            Image(systemName: symbol)
                .padding(.top, 1)
            Text(text)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 0)
        }
        .font(.callout)
        .foregroundStyle(tint)
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .fill(tint.opacity(0.12))
        )
    }
}

// MARK: - 单条会话详情

struct SessionInspector: View {
    let detail: SessionDetail

    private var workspaceLine: String {
        if !detail.workspacePaths.isEmpty {
            return localizedPathList(detail.workspacePaths)
        }
        return detail.workspace.isEmpty ? "" : homePath(detail.workspace)
    }

    private var listedFiles: [SessionFile] {
        detail.files.filter { $0.kind != "子代理" }
    }

    private var fileGroups: [(String, [SessionFile])] {
        let order = ["会话数据", "转录", "工具输出", "附件", "其他"]
        return order.compactMap { kind in
            let rows = listedFiles.filter { $0.kind == kind }
            return rows.isEmpty ? nil : (kind, rows)
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 22) {
            header
            facts
            subagents
            files
            touched
        }
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(localizedTitle(detail.title))
                .font(.title2.weight(.semibold))
                .fixedSize(horizontal: false, vertical: true)
            Text("\(relativeAge(detail.updatedMs)) · \(localizedSource(detail.source))")
                .font(.subheadline)
                .foregroundStyle(.secondary)
            if detail.inUse {
                Label(L10n.t("会话库仍被打开"), systemImage: "exclamationmark.circle")
                    .font(.callout)
                    .foregroundStyle(.orange)
            }
            if !workspaceLine.isEmpty {
                Text(workspaceLine)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .textSelection(.enabled)
                    .lineLimit(2)
            }
        }
    }

    private var facts: some View {
        LazyVGrid(columns: [GridItem(.flexible(), spacing: 12), GridItem(.flexible(), spacing: 12)], spacing: 12) {
            StatTile(title: L10n.t("占用"), valueText: byteText(detail.totalBytes), symbol: "internaldrive")
            StatTile(title: L10n.t("文件"), valueText: detail.truncated ? "\(detail.files.count)+" : "\(detail.files.count)", symbol: "doc")
            StatTile(title: L10n.t("转录"), valueText: "\(detail.transcriptLines)", symbol: "text.bubble")
            StatTile(title: L10n.t("子代理"), valueText: "\(detail.subagents.count)", symbol: "person.2")
            StatTile(title: L10n.t("回合"), valueText: "\(detail.turns)", symbol: "arrow.triangle.2.circlepath")
            StatTile(title: "agentKv", valueText: byteText(detail.blobBytes), symbol: "square.stack.3d.up")
        }
    }

    private var subagents: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(L10n.t("子代理"))
                .font(.subheadline.weight(.semibold))
            if detail.subagents.isEmpty {
                Text(L10n.t("没有子代理会话。"))
                    .font(.callout)
                    .foregroundStyle(.secondary)
            } else {
                VStack(spacing: 0) {
                    ForEach(Array(detail.subagents.enumerated()), id: \.element.id) { index, child in
                        if index > 0 {
                            Divider().padding(.leading, 12)
                        }
                        VStack(alignment: .leading, spacing: 3) {
                            HStack(alignment: .firstTextBaseline) {
                                Text(localizedTitle(child.title.isEmpty ? "子代理" : child.title))
                                    .lineLimit(2)
                                Spacer(minLength: 8)
                                Text(relativeAge(child.updatedMs))
                                    .font(.callout.monospacedDigit())
                                    .foregroundStyle(.secondary)
                            }
                            Text(subagentMeta(child))
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .textSelection(.enabled)
                        }
                        .padding(.horizontal, 12)
                        .padding(.vertical, 8)
                    }
                }
                .background(inspectorCard)
            }
        }
    }

    private var files: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(L10n.t("文件"))
                .font(.subheadline.weight(.semibold))
            Text(fileSummary)
                .font(.caption)
                .foregroundStyle(.secondary)
            if listedFiles.isEmpty {
                Text(L10n.t("没有单独的文件。"))
                    .font(.callout)
                    .foregroundStyle(.secondary)
            } else {
                ForEach(fileGroups, id: \.0) { kind, rows in
                    VStack(alignment: .leading, spacing: 0) {
                        Text(localizedKind(kind))
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(.secondary)
                            .padding(.horizontal, 12)
                            .padding(.top, 10)
                            .padding(.bottom, 4)
                        ForEach(Array(rows.enumerated()), id: \.element.id) { index, file in
                            if index > 0 {
                                Divider().padding(.leading, 12)
                            }
                            VStack(alignment: .leading, spacing: 2) {
                                HStack {
                                    Text(file.name)
                                        .lineLimit(1)
                                    Spacer(minLength: 8)
                                    Text(byteText(file.bytes))
                                        .font(.callout.monospacedDigit())
                                        .foregroundStyle(.secondary)
                                }
                                Text(L10n.t("创建 %@ · 修改 %@", clockText(file.createdMs), clockText(file.updatedMs)))
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                                Text(homePath(file.path))
                                    .font(.caption2)
                                    .foregroundStyle(.tertiary)
                                    .textSelection(.enabled)
                                    .lineLimit(2)
                            }
                            .padding(.horizontal, 12)
                            .padding(.vertical, 7)
                        }
                    }
                    .background(inspectorCard)
                }
            }
        }
    }

    private var touched: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(L10n.t("改动过的文件"))
                .font(.subheadline.weight(.semibold))
            if detail.touched.isEmpty {
                Text(L10n.t("没有检查点记录。"))
                    .font(.callout)
                    .foregroundStyle(.secondary)
            } else {
                VStack(spacing: 0) {
                    ForEach(Array(detail.touched.enumerated()), id: \.element.id) { index, file in
                        if index > 0 {
                            Divider().padding(.leading, 12)
                        }
                        HStack(alignment: .firstTextBaseline, spacing: 8) {
                            Text((file.path as NSString).lastPathComponent)
                                .lineLimit(1)
                            Spacer(minLength: 8)
                            Text(file.exists ? byteText(file.bytes) : L10n.t("已不在"))
                                .font(.caption.monospacedDigit())
                                .foregroundStyle(.secondary)
                        }
                        .padding(.horizontal, 12)
                        .padding(.vertical, 7)
                        .help(homePath(file.path))
                    }
                }
                .background(inspectorCard)
            }
        }
    }

    private var inspectorCard: some View {
        RoundedRectangle(cornerRadius: 12, style: .continuous)
            .fill(Color(nsColor: .controlBackgroundColor))
    }

    private var fileSummary: String {
        let created = clockText(detail.createdMs)
        let updated = clockText(detail.updatedMs)
        var parts = [
            L10n.t("创建 %@", created),
            L10n.t("更新 %@", updated),
            L10n.t("共 %@", byteText(detail.totalBytes)),
        ]
        if detail.messages > 0 {
            parts.append(L10n.t("%lld 条消息", Int64(detail.messages)))
        }
        if detail.checkpoints > 0 {
            parts.append(L10n.t("%lld 个检查点", Int64(detail.checkpoints)))
        }
        if detail.prompts > 0 {
            parts.append(L10n.t("%lld 条提示", Int64(detail.prompts)))
        }
        if detail.blobCount > 0 {
            parts.append(L10n.t("%lld 个 agentKv 块", Int64(detail.blobCount)))
        }
        if detail.truncated {
            parts.append(L10n.t("文件较多，只列出前 %lld 个", Int64(detail.files.count)))
        }
        return parts.joined(separator: " · ")
    }

    private func subagentMeta(_ child: SubagentInfo) -> String {
        var parts = [byteText(child.bytes), L10n.t("%lld 条", Int64(child.messages)), L10n.t("创建 %@", clockText(child.createdMs))]
        if !child.path.isEmpty {
            parts.append(homePath(child.path))
        }
        return parts.joined(separator: " · ")
    }
}

// MARK: - 删除预览

struct DetailPane: View {
    @ObservedObject var model: CleanerModel
    @Binding var daysText: String
    var days: Binding<Int>
    @Binding var cleanupScope: CleanupScope
    @Binding var vacuum: Bool
    @Binding var confirmDelete: Bool
    var hiddenSelectedCount: Int
    /// 详情页要单独删的那一条。和左侧圆圈的批量勾选分开。
    @State private var confirmInspected = false

    private var chosen: [Chat] { model.selectedChats }
    private var inUseCount: Int { chosen.filter(\.inUse).count }

    var body: some View {
        VStack(spacing: 0) {
            Group {
                if let inspected = model.inspectedChat {
                    sessionDetail(inspected)
                } else {
                    CleanupPanel(
                        model: model,
                        daysText: $daysText,
                        days: days,
                        cleanupScope: $cleanupScope,
                        vacuum: $vacuum,
                        chosenCount: chosen.count,
                        inUseCount: inUseCount,
                        hiddenSelectedCount: hiddenSelectedCount
                    )
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            if !chosen.isEmpty {
                actionBar
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .safeAreaPadding(.top, 4)
        .background(Color(nsColor: .windowBackgroundColor))
        .alert(confirmTitle, isPresented: $confirmDelete) {
            Button(L10n.t("取消"), role: .cancel) {}
            Button(L10n.t("删除"), role: .destructive) {
                Task { await model.deleteSelected(vacuum: vacuum) }
            }
        } message: {
            Text(confirmMessage)
        }
    }

    private func sessionDetail(_ inspected: Chat) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 12) {
                Button {
                    model.clearInspect()
                } label: {
                    Label(L10n.t("返回清理"), systemImage: "chevron.backward")
                        .font(.callout.weight(.medium))
                        .foregroundStyle(Theme.accent)
                }
                .buttonStyle(.plain)
                .help(Text(L10n.t("回到清理面板")))
                Spacer(minLength: 8)
                Button {
                    requestDeleteOne()
                } label: {
                    Text(L10n.t("删除此会话"))
                        .font(.callout.weight(.medium))
                        .foregroundStyle(Color.white)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 5)
                        .background(
                            RoundedRectangle(cornerRadius: 8, style: .continuous)
                                .fill(model.busy.isEmpty ? Theme.danger : Theme.danger.opacity(0.45))
                        )
                }
                .buttonStyle(.plain)
                .allowsHitTesting(!model.isBusy)
                .help(Text(L10n.t("只删除正在查看的这一条，以及它的子会话")))
            }
            .padding(.horizontal, 24)
            .padding(.top, 16)
            .padding(.bottom, 4)

            ScrollView {
                if let detail = model.detail, detail.id == inspected.id {
                    SessionInspector(detail: detail)
                        .padding(24)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
            .id(inspected.id)
            .defaultScrollAnchor(.top)
        }
        .alert(Text(L10n.t("删除这条会话？")), isPresented: $confirmInspected) {
            Button(L10n.t("取消"), role: .cancel) {}
            Button(L10n.t("删除"), role: .destructive) {
                let id = inspected.id
                Task { await model.deleteIds([id], vacuum: false) }
            }
        } message: {
            Text(singleDeleteMessage(inspected))
        }
    }

    private func requestDeleteOne() {
        guard !model.isBusy else { return }
        if !model.busy.isEmpty {
            model.notice = Notice(title: L10n.t("暂时不能删除"), message: model.busy)
            return
        }
        confirmInspected = true
    }

    private func singleDeleteMessage(_ chat: Chat) -> String {
        let raw = localizedTitle(chat.title)
        let title = raw.count > 24 ? String(raw.prefix(24)) + "…" : raw
        if chat.inUse {
            return L10n.t("「%@」的会话库仍被打开。若退出前仍被占用，这次删除会被拦住。子会话会一起删除，不能从应用里恢复。", title)
        }
        return L10n.t("将删除「%@」，子会话会一起删除。不能从应用里恢复。", title)
    }

    private var actionBar: some View {
        HStack(spacing: 16) {
            Spacer(minLength: 12)
            Button {
                requestDelete()
            } label: {
                Text(chosen.isEmpty ? L10n.t("删除") : L10n.t("删除 %lld 条", Int64(chosen.count)))
                    .font(.body.weight(.medium))
                    .foregroundStyle(deleteLooksIdle ? Theme.dangerInk : Color.white)
                    .frame(minWidth: 148)
                    .padding(.horizontal, 14)
                    .padding(.vertical, 6)
                    .background(
                        RoundedRectangle(cornerRadius: 8, style: .continuous)
                            .fill(deleteLooksIdle ? Theme.danger.opacity(0.16) : Theme.danger)
                    )
            }
            .buttonStyle(.plain)
            .allowsHitTesting(!model.isBusy)
            .keyboardShortcut(.return, modifiers: .command)
        }
        .padding(.horizontal, 20)
        .padding(.vertical, 14)
        .background(.bar)
        .overlay(alignment: .top) { Divider() }
    }

    /// 没勾选、正在读取或数据库被占用时，按钮保持淡色，但除了读取中以外都可以点，用来弹出原因。
    private var deleteLooksIdle: Bool {
        chosen.isEmpty || model.isBusy || !model.busy.isEmpty
    }

    private var confirmTitle: String {
        if chosen.count == 1 {
            return L10n.t("删除这条会话？")
        }
        return L10n.t("删除 %lld 条会话？", Int64(chosen.count))
    }

    private var confirmMessage: String {
        if inUseCount > 0 {
            return L10n.t("其中 %lld 条的会话库仍被打开。若退出前仍被占用，这次删除会被拦住。删除后不能从应用里恢复。", Int64(inUseCount))
        }
        return L10n.t("删除后不能从应用里恢复。")
    }

    private func requestDelete() {
        guard !model.isBusy else { return }
        if chosen.isEmpty {
            model.notice = Notice(title: L10n.t("还没有勾选会话"), message: emptySelectionMessage)
            return
        }
        if !model.busy.isEmpty {
            model.notice = Notice(title: L10n.t("暂时不能删除"), message: model.busy)
            return
        }
        confirmDelete = true
    }

    private var emptySelectionMessage: String {
        let viewing = L10n.t("点标题只是查看，勾选左侧圆圈后才能删除。")
        guard let chat = model.inspectedChat else {
            return L10n.t("当前条件没有勾上会话。可以改天数或范围，也可以在左侧勾选。")
        }
        let raw = localizedTitle(chat.title)
        let title = raw.count > 24 ? String(raw.prefix(24)) + "…" : raw
        return L10n.t("正在查看的「%@」还没有勾选。%@", title, viewing)
    }
}

/// 右侧默认内容。按天数和范围勾选要删的会话，缓存清理单独放在下面。
private struct CleanupPanel: View {
    @ObservedObject var model: CleanerModel
    @Binding var daysText: String
    var days: Binding<Int>
    @Binding var cleanupScope: CleanupScope
    @Binding var vacuum: Bool
    var chosenCount: Int
    var inUseCount: Int
    var hiddenSelectedCount: Int

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                VStack(alignment: .leading, spacing: 6) {
                    Text(L10n.t("清理会话"))
                        .font(.title2.weight(.semibold))
                    Text(L10n.t("超过下面天数，并且落在所选范围里的会话会被勾上。点左侧标题只查看文件和子代理。"))
                        .font(.callout)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }

                VStack(alignment: .leading, spacing: 8) {
                    Text(L10n.t("距上次更新超过"))
                        .font(.subheadline.weight(.medium))
                    HStack(spacing: 8) {
                        TextField("7", text: $daysText)
                            .frame(width: 64)
                            .multilineTextAlignment(.center)
                            .textFieldStyle(.roundedBorder)
                            .monospacedDigit()
                        Stepper(value: days, in: 1...3650) {
                            Text(L10n.t("天数"))
                        }
                        .labelsHidden()
                        .fixedSize()
                        Text(days.wrappedValue == 1 ? L10n.t("天.one") : L10n.t("天"))
                            .foregroundStyle(.secondary)
                        Spacer(minLength: 0)
                    }
                    .font(.callout)
                }

                VStack(alignment: .leading, spacing: 8) {
                    Text(L10n.t("范围"))
                        .font(.subheadline.weight(.medium))
                    VStack(spacing: 0) {
                        ForEach(Array(CleanupScope.allCases.enumerated()), id: \.element.id) { index, scope in
                            if index > 0 {
                                Divider().padding(.leading, 40)
                            }
                            scopeRow(scope)
                        }
                    }
                    .background(cardFill)
                }

                VStack(alignment: .leading, spacing: 6) {
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Text(L10n.t("将删除"))
                            .font(.subheadline)
                            .foregroundStyle(.secondary)
                        Text("\(chosenCount)")
                            .font(.system(size: 40, weight: .semibold, design: .rounded))
                            .monospacedDigit()
                        Text(chosenCount == 1 ? L10n.t("条.one") : L10n.t("条"))
                            .font(.title3)
                            .foregroundStyle(.secondary)
                    }
                    if inUseCount > 0 {
                        Label(L10n.t("其中 %lld 条的会话库仍被打开，删除会被拦住", Int64(inUseCount)), systemImage: "exclamationmark.circle")
                            .font(.callout)
                            .foregroundStyle(.orange)
                    }
                    if hiddenSelectedCount > 0 {
                        Text(L10n.t("其中 %lld 条不在当前列表里。左侧筛选只影响显示，不改变删除范围。", Int64(hiddenSelectedCount)))
                            .font(.callout)
                            .foregroundStyle(.orange)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    Text(L10n.t("左侧圆圈可以增减。改天数或范围后，按新条件重新勾选。"))
                        .font(.callout)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                    VStack(alignment: .leading, spacing: 8) {
                        NoteRow(symbol: "checkmark.circle", text: L10n.t("没勾选的会话保持不动。"))
                        NoteRow(symbol: "arrow.down.right", text: L10n.t("子会话会随父会话一起删除。"))
                        NoteRow(symbol: "square.stack.3d.up", text: L10n.t("agentKv 哈希块不在这一步删除。"))
                        NoteRow(symbol: "clock.arrow.circlepath", text: L10n.t("删除后不能从应用里恢复。"))
                    }
                    .padding(.top, 4)
                    Toggle(isOn: $vacuum) {
                        Text(L10n.t("删除后压缩数据库"))
                    }
                    .toggleStyle(.checkbox)
                    .disabled(model.isBusy)
                    .padding(.top, 4)
                }

                if !model.selectedChats.isEmpty {
                    chosenPreview
                }

                Divider()

                VStack(alignment: .leading, spacing: 8) {
                    Text(L10n.t("清理缓存"))
                        .font(.title3.weight(.semibold))
                    Text(L10n.t("清掉可重建缓存、无主会话记录和 state.vscdb.backup。不删除会话。"))
                        .font(.callout)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                    Button {
                        Task { await model.prepareCaches() }
                    } label: {
                        Label(L10n.t("清理缓存"), systemImage: "externaldrive")
                            .font(.callout.weight(.medium))
                            .foregroundStyle(.primary)
                            .padding(.horizontal, 12)
                            .padding(.vertical, 6)
                            .background(
                                RoundedRectangle(cornerRadius: 8, style: .continuous)
                                    .fill(Color.primary.opacity(0.06))
                            )
                    }
                    .buttonStyle(.plain)
                    .disabled(model.isBusy)
                    .help(Text(L10n.t("清理可重建缓存和无主会话记录")))
                }
            }
            .padding(24)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private func scopeRow(_ scope: CleanupScope) -> some View {
        let picked = cleanupScope == scope
        return Button {
            cleanupScope = scope
        } label: {
            HStack(alignment: .center, spacing: 10) {
                Image(systemName: picked ? "checkmark.circle.fill" : "circle")
                    .font(.system(size: 18))
                    .foregroundStyle(picked ? Theme.accent : Color.secondary.opacity(0.45))
                    .frame(width: 22)
                VStack(alignment: .leading, spacing: 2) {
                    Text(scope.title)
                        .font(.callout.weight(.medium))
                        .foregroundStyle(.primary)
                    Text(scope.detail)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Spacer(minLength: 8)
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 9)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private var chosenPreview: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(L10n.t("已勾选"))
                .font(.subheadline.weight(.semibold))
            VStack(spacing: 0) {
                let preview = Array(model.selectedChats.prefix(6))
                ForEach(Array(preview.enumerated()), id: \.element.id) { index, chat in
                    if index > 0 {
                        Divider().padding(.leading, 12)
                    }
                    HStack(spacing: 8) {
                        Text(localizedTitle(chat.title))
                            .lineLimit(1)
                        Spacer(minLength: 8)
                        Text(chat.relativeTime)
                            .font(.callout.monospacedDigit())
                            .foregroundStyle(.secondary)
                    }
                    .padding(.horizontal, 12)
                    .padding(.vertical, 7)
                }
            }
            .background(cardFill)
            if model.selectedChats.count > 6 {
                Text(L10n.t("还有 %lld 条", Int64(model.selectedChats.count - 6)))
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
        }
    }

    private var cardFill: some View {
        RoundedRectangle(cornerRadius: 12, style: .continuous)
            .fill(Color(nsColor: .controlBackgroundColor))
    }
}

struct StatTile: View {
    let title: String
    let valueText: String
    let symbol: String

    init(title: String, value: Int, symbol: String) {
        self.title = title
        self.valueText = value.formatted()
        self.symbol = symbol
    }

    init(title: String, valueText: String, symbol: String) {
        self.title = title
        self.valueText = valueText
        self.symbol = symbol
    }

    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: symbol)
                .font(.body)
                .foregroundStyle(Theme.accent)
                .frame(width: 28, height: 28)
                .background(
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .fill(Theme.accent.opacity(0.12))
                )
            VStack(alignment: .leading, spacing: 1) {
                Text(valueText)
                    .font(.title3.weight(.semibold).monospacedDigit())
                Text(title)
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            Spacer(minLength: 0)
        }
        .padding(12)
        .background(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .fill(Color(nsColor: .controlBackgroundColor))
        )
    }
}

struct NoteRow: View {
    let symbol: String
    let text: String

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Image(systemName: symbol)
                .frame(width: 16)
                .foregroundStyle(Theme.accent)
            Text(text)
                .fixedSize(horizontal: false, vertical: true)
        }
        .font(.callout)
        .foregroundStyle(.secondary)
    }
}

// MARK: - 清理缓存

struct CacheSheet: View {
    let preview: CachePreview
    let isWorking: Bool
    let onCancel: () -> Void
    let onClean: () -> Void

    private var totalBytes: Int {
        preview.targets.reduce(0) { $0 + $1.bytes }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            HStack(alignment: .center, spacing: 12) {
                Image(systemName: "externaldrive")
                    .font(.title3)
                    .foregroundStyle(Theme.accent)
                    .frame(width: 36, height: 36)
                    .background(Circle().fill(Theme.accent.opacity(0.12)))
                VStack(alignment: .leading, spacing: 2) {
                    Text(L10n.t("清理可重建缓存"))
                        .font(.headline)
                    Text(subtitle)
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                }
            }

            targetList

            Text(L10n.t("不删除设置、登录数据和正在使用的数据库。"))
                .font(.caption)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)

            HStack {
                Spacer()
                Button(L10n.t("取消"), action: onCancel)
                    .keyboardShortcut(.cancelAction)
                    .disabled(isWorking)
                Button(action: onClean) {
                    Text(L10n.t("清理"))
                        .frame(minWidth: 64)
                }
                .buttonStyle(.borderedProminent)
                .disabled(isWorking)
            }
        }
        .padding(24)
        .frame(width: 480)
        .overlay {
            if isWorking {
                LoadingCover(title: L10n.t("正在清理"), hint: L10n.t("请稍候"))
            }
        }
    }

    private var subtitle: String {
        if preview.targets.isEmpty {
            return L10n.t("只清理已经没有对应会话的旧记录")
        }
        let size = ByteCountFormatter.string(fromByteCount: Int64(totalBytes), countStyle: .file)
        return L10n.t("%lld 项，约 %@", Int64(preview.targets.count), size)
    }

    @ViewBuilder
    private var targetList: some View {
        if preview.targets.isEmpty {
            Text(L10n.t("没有缓存目录。仍会清掉没有对应会话的旧记录。"))
                .font(.callout)
                .foregroundStyle(.secondary)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(12)
                .background(cardFill)
        } else {
            ScrollView {
                VStack(spacing: 0) {
                    ForEach(Array(preview.targets.enumerated()), id: \.element.id) { index, target in
                        if index > 0 {
                            Divider().padding(.leading, 40)
                        }
                        HStack(spacing: 10) {
                            Image(systemName: "folder")
                                .foregroundStyle(.secondary)
                                .frame(width: 18)
                            Text(target.label)
                                .lineLimit(1)
                            Spacer(minLength: 8)
                            Text(ByteCountFormatter.string(fromByteCount: Int64(target.bytes), countStyle: .file))
                                .font(.callout.monospacedDigit())
                                .foregroundStyle(.secondary)
                        }
                        .padding(.horizontal, 12)
                        .padding(.vertical, 8)
                    }
                }
            }
            .frame(maxHeight: 240)
            .background(cardFill)
        }
    }

    private var cardFill: some View {
        RoundedRectangle(cornerRadius: 12, style: .continuous)
            .fill(Color(nsColor: .controlBackgroundColor))
    }
}
