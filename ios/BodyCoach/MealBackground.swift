import BackgroundTasks
import UIKit

/// Keep user-initiated reads alive and recover their persisted checkpoints when iOS offers runtime.
@MainActor final class MealBackground {
    static let shared = MealBackground()
    private let bundleID = Bundle.main.bundleIdentifier ?? "org.foodnote.coach"
    private var refreshID: String { bundleID + ".refresh" }
    private var processingID: String { bundleID + ".meal.retry" }
    private var continuedID: String { bundleID + ".meal.active" }
    private var model: AppModel?
    private var reports: CoachReports?
    private var cancellations: [UUID: () -> Void] = [:]
    private var assertion = UIBackgroundTaskIdentifier.invalid
    private var continued: BGTask?
    private var processingGrant: BGTask?
    private var anyFailure = false

    func configure(model: AppModel, reports: CoachReports) {
        guard self.model == nil else { return }
        self.model = model
        self.reports = reports
        for id in [refreshID, processingID] {
            BGTaskScheduler.shared.register(forTaskWithIdentifier: id, using: .main) { [weak self] task in
                Task { @MainActor in self?.run(task) }
            }
        }
        if #available(iOS 26.0, *) {
            BGTaskScheduler.shared.register(forTaskWithIdentifier: continuedID, using: .main) { [weak self] task in
                Task { @MainActor in self?.attach(task) }
            }
        }
    }

    func scheduleRefresh() {
        let request = BGAppRefreshTaskRequest(identifier: refreshID)
        request.earliestBeginDate = Date(timeIntervalSinceNow: 15 * 60)
        try? BGTaskScheduler.shared.submit(request)
    }

    func schedulePending() {
        guard model?.hasPendingMealReads == true else {
            BGTaskScheduler.shared.cancel(taskRequestWithIdentifier: processingID)
            return
        }
        let request = BGProcessingTaskRequest(identifier: processingID)
        request.requiresNetworkConnectivity = true
        request.earliestBeginDate = Date(timeIntervalSinceNow: 60)
        try? BGTaskScheduler.shared.submit(request)
    }

    private func run(_ grant: BGTask) {
        let isRefresh = grant.identifier == refreshID
        if isRefresh { scheduleRefresh() }
        else { processingGrant = grant }
        var finished = false
        func finish(_ success: Bool) {
            guard !finished else { return }
            finished = true
            if processingGrant === grant { processingGrant = nil }
            grant.setTaskCompleted(success: success)
        }
        let work = Task {
            guard let model, let reports else { finish(false); return }
            if isRefresh {
                async let coach: Void = reports.backgroundRefresh()
                async let food: Void = MealReminders.shared.refresh()
                _ = await (coach, food)
            } else {
                await model.resumeMealReadsAndWait()
            }
            schedulePending()
            finish(!Task.isCancelled && (isRefresh || !model.hasPendingMealReads))
        }
        grant.expirationHandler = {
            work.cancel()
            Task { @MainActor in
                if isRefresh {
                    self.reports?.cancelBackgroundRefresh()
                    MealReminders.shared.cancelRefresh()
                } else { self.cancelReads() }
                finish(false)
            }
        }
    }

    func begin(_ title: String, userInitiated: Bool, cancel: @escaping () -> Void) -> UUID {
        let id = UUID()
        cancellations[id] = cancel
        if cancellations.count == 1 {
            anyFailure = false
            assertion = UIApplication.shared.beginBackgroundTask(withName: title) { [weak self] in
                Task { @MainActor in
                    guard let self else { return }
                    self.endAssertion()
                    if self.continued == nil && self.processingGrant == nil { self.cancelReads() }
                }
            }
        }
        if userInitiated, continued == nil, #available(iOS 26.0, *), UIApplication.shared.applicationState == .active {
            let request = BGContinuedProcessingTaskRequest(identifier: continuedID, title: "食记正在处理餐食", subtitle: title)
            request.strategy = .fail
            try? BGTaskScheduler.shared.submit(request)
        }
        schedulePending()
        return id
    }

    @available(iOS 26.0, *)
    private func attach(_ grant: BGTask) {
        guard let job = grant as? BGContinuedProcessingTask, !cancellations.isEmpty, continued == nil else {
            grant.setTaskCompleted(success: false); return
        }
        continued = job
        job.progress.totalUnitCount = 100
        job.progress.completedUnitCount = 1
        job.expirationHandler = { [weak self] in
            Task { @MainActor in
                guard let self, self.continued === job else { return }
                self.continued = nil
                self.cancelReads()
                job.setTaskCompleted(success: false)
            }
        }
    }

    func progress(_ detail: String, percent: Int64) {
        if #available(iOS 26.0, *), let job = continued as? BGContinuedProcessingTask {
            job.progress.completedUnitCount = max(job.progress.completedUnitCount, min(99, percent))
            job.updateTitle("食记正在处理餐食", subtitle: detail)
        }
    }

    private func cancelReads() {
        for cancel in Array(cancellations.values) { cancel() }
        schedulePending()
    }

    private func endAssertion() {
        if assertion != .invalid { UIApplication.shared.endBackgroundTask(assertion); assertion = .invalid }
    }

    func finish(_ id: UUID, success: Bool) {
        cancellations.removeValue(forKey: id)
        anyFailure = anyFailure || !success
        guard cancellations.isEmpty else { return }
        endAssertion()
        if #available(iOS 26.0, *), let job = continued as? BGContinuedProcessingTask {
            if !anyFailure { job.progress.completedUnitCount = job.progress.totalUnitCount }
            job.setTaskCompleted(success: !anyFailure)
        }
        continued = nil
        if #available(iOS 26.0, *) { BGTaskScheduler.shared.cancel(taskRequestWithIdentifier: continuedID) }
        schedulePending()
    }
}
