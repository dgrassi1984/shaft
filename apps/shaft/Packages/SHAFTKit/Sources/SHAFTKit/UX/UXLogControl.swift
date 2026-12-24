import Foundation
import Observation

@MainActor @Observable public final class UXLogControl {
    public static let shared = UXLogControl(log: .shared, defaults: .standard)

    public var isOn: Bool {
        get { enabled }
        set {
            defaults.set(newValue, forKey: UXLog.overrideKey)
            applySwitch()
        }
    }

    public private(set) var followsServer: Bool
    public private(set) var waiting = 0
    public private(set) var lastSent: Date?

    private var enabled = false
    @ObservationIgnored private let log: UXLog
    @ObservationIgnored private let defaults: UserDefaults
    @ObservationIgnored private let clock: @Sendable () -> TimeInterval
    @ObservationIgnored private var client: APIClient?
    @ObservationIgnored private var attachment = 0
    @ObservationIgnored private var loop: Task<Void, Never>?
    @ObservationIgnored private var upload: Task<Void, Never>?
    @ObservationIgnored private var refreshing = false
    @ObservationIgnored private var unauthorized = false
    @ObservationIgnored private var needsRefresh = false
    @ObservationIgnored private var retryAt: TimeInterval = 0
    @ObservationIgnored private var retryDelay: TimeInterval = 0

    init(log: UXLog, defaults: UserDefaults,
         clock: @escaping @Sendable () -> TimeInterval = { Double(clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW)) / 1e9 }) {
        self.log = log
        self.defaults = defaults
        self.clock = clock
        followsServer = defaults.object(forKey: UXLog.overrideKey) == nil
        log.observe(change: { [weak self] in
            Task { @MainActor in
                if let self { self.waiting = self.log.waitingCount }
            }
        }, foreground: { [weak self] in
            Task { @MainActor in await self?.contact() }
        })
    }

    deinit {
        loop?.cancel()
        upload?.cancel()
    }

    public func attach(client: APIClient?) {
        #if !os(watchOS)
        let origin = client.map { LocalFiles.serverOrigin($0.credential.baseURL) }
        if origin != self.client.map({ LocalFiles.serverOrigin($0.credential.baseURL) }) { lastSent = nil }
        attachment += 1
        loop?.cancel()
        upload?.cancel()
        refreshing = false
        unauthorized = false
        needsRefresh = false
        resetRetry()
        let attached = log.attach(origin: origin)
        self.client = attached ? client : nil
        applySwitch()
        guard attached else { return }
        loop = Task { [weak self] in
            await self?.contact()
            while !Task.isCancelled {
                do { try await Task.sleep(for: .seconds(60)) } catch { return }
                await self?.contact()
            }
        }
        #endif
    }

    public func refresh() async {
        guard let client, !refreshing, !unauthorized, !Task.isCancelled else { return }
        let attached = attachment
        refreshing = true
        defer { if attached == attachment { refreshing = false } }
        do {
            let serverDefault = try await client.uxDefault()
            guard attached == attachment, !Task.isCancelled else { return }
            defaults.set(serverDefault, forKey: UXLog.defaultKey)
        } catch {
            guard attached == attachment, !Task.isCancelled, !APIError.isCancellation(error) else { return }
            if (error as? APIError)?.status == 401 {
                unauthorized = true
                upload?.cancel()
                return
            }
        }
        applySwitch()
        if needsRefresh {
            needsRefresh = false
            await sendNow()
        }
    }

    public func sendNow() async {
        while let upload {
            let attached = attachment
            await upload.value
            guard attached == attachment, !Task.isCancelled else { return }
            // An attach can cancel an older upload while its network task winds down.
            if self.upload == nil, !upload.isCancelled { return }
        }
        guard let client, enabled, !unauthorized, !needsRefresh, clock() >= retryAt, !Task.isCancelled else { return }
        let attached = attachment
        let task = Task { [weak self] in
            defer { self?.upload = nil }
            await self?.drain(client, attached: attached)
        }
        upload = task
        await task.value
    }

    private func applySwitch() {
        let choice = defaults.object(forKey: UXLog.overrideKey) as? Bool
        followsServer = choice == nil
        let shouldRecord = client != nil && (choice ?? defaults.bool(forKey: UXLog.defaultKey))
        if !shouldRecord {
            upload?.cancel()
            resetRetry()
        }
        log.setOn(shouldRecord)
        enabled = log.isOn
        waiting = log.waitingCount
    }

    private func contact() async {
        let attached = attachment
        await refresh()
        guard attached == attachment else { return }
        await sendNow()
    }

    private func drain(_ client: APIClient, attached: Int) async {
        // The queue can grow while we send. A contact drains the batches closed at its start.
        guard let last = log.closeSegment() else { return }
        defer { waiting = log.waitingCount }
        while attached == attachment, enabled, !unauthorized, !Task.isCancelled,
              let segment = log.oldestSegment, segment.batch <= last {
            do {
                let data = try Data(contentsOf: segment.url)
                let (version, build) = segment.release
                try await client.sendUX(batch: segment.batch, jsonLines: data, version: version, build: build)
                guard attached == attachment, enabled, !Task.isCancelled else { return }
                lastSent = Date()
            } catch {
                guard attached == attachment, enabled, !Task.isCancelled, !APIError.isCancellation(error) else { return }
                switch (error as? APIError)?.status {
                case 400: break
                case 404: needsRefresh = true; return
                case 401: unauthorized = true; return
                default:
                    if log.oldestSegment?.batch != segment.batch { continue }
                    retryDelay = min(900, max(5, retryDelay * 2))
                    retryAt = clock() + retryDelay
                    return
                }
            }
            guard log.remove(segment) else { return }
            resetRetry()
        }
    }

    private func resetRetry() {
        retryDelay = 0
        retryAt = 0
    }
}
