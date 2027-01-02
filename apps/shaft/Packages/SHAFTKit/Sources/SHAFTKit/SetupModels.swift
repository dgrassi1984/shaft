import Foundation

/// `GET /setup/secrets`: the names of the settable keys already stored, in the server's order.
public struct SetupSecretNames: Codable, Sendable, Equatable {
    public let names: [String]
}

// The setup routes (docs/app-api.md §18): what the Mac app's setup wizard reads back. Decoded from the server's own
// fixtures (supervisor/tests/app_api_fixtures/setup-*.json, access.json, google-*.json).

/// `POST /setup/instance`: the steps done (`new`, `config`, `drive`). A refusal carries the steps already done in
/// `ServerError.done`.
public struct SetupInstanceResponse: Codable, Sendable, Equatable {
    public var instance: String
    public var done: [String]
    public var paused: Bool
}

/// `POST /instances/<n>/delete`: the instance removed, and where its archive went (RESTORE.md inside).
public struct DeleteInstanceResponse: Codable, Sendable, Equatable {
    public var deleted: String
    public var archive: String?
}

/// `GET /setup/drives`: four starting drives; `suggests` names the access rows to pre-tick (`DrivePreset.grants`).
public struct DrivePresets: Codable, Sendable, Equatable {
    public var drives: [DrivePreset]
}

public struct DrivePreset: Codable, Sendable, Equatable, Identifiable {
    /// The access rows a drive may suggest, as the server names them.
    public static let grants = ["folder", "browser", "web", "telegram", "mail", "calendar", "drive", "chat"]

    public var id: String
    public var title: String
    public var text: String
    public var suggests: [String]
}

/// `POST /setup/provider`: the provider's model fields. Which ones a provider takes is the verb's to decide (`custom`
/// needs `model`, `baseUrl` and the prices); a nil field is not sent. The key itself is never here: it goes first, alone,
/// through `POST /setup/secret`.
public struct ProviderRequest: Codable, Sendable, Equatable {
    public var provider: String
    public var model: String?
    public var judgeModel: String?
    public var baseUrl: String?
    public var priceIn: Double?
    public var priceOut: Double?
    public var judgePriceIn: Double?
    public var judgePriceOut: Double?
    public var vision: Bool?

    public init(provider: String, model: String? = nil, judgeModel: String? = nil, baseUrl: String? = nil,
                priceIn: Double? = nil, priceOut: Double? = nil, judgePriceIn: Double? = nil,
                judgePriceOut: Double? = nil, vision: Bool? = nil) {
        self.provider = provider
        self.model = model
        self.judgeModel = judgeModel
        self.baseUrl = baseUrl
        self.priceIn = priceIn
        self.priceOut = priceOut
        self.judgePriceIn = judgePriceIn
        self.judgePriceOut = judgePriceOut
        self.vision = vision
    }
}

/// `POST /setup/provider`: what the provider's preset covers and what stays off, and why.
public struct ProviderUseResponse: Codable, Sendable, Equatable {
    public var provider: String
    /// The instance model it suggests: a new instance's `LLM_MODEL`.
    public var model: String
    public var changed: [String]
    public var covers: [String]
    public var off: [Off]
    public var notLive: [String]

    public struct Off: Codable, Sendable, Equatable {
        public var function: String
        public var why: String
    }
}

/// `POST /setup/provider/check`: one live call per configured model of the provider.
public struct ProviderCheckResponse: Codable, Sendable, Equatable {
    public var provider: String
    public var ok: Bool
    public var models: [Row]

    public struct Row: Codable, Sendable, Equatable {
        public var ok: Bool
        public var model: String?
        public var error: String?
    }
}

/// `POST /setup/autonomy/<n>`: what the operator's first answered reply does, `resume` or `stay`.
public struct SetupAutonomyResponse: Codable, Sendable, Equatable {
    public var instance: String
    public var then: String
}

public struct RemarkableAccess: Codable, Sendable, Equatable {
    public var on: Bool
    public var paired: Bool
    public var connectUrl: String
}

public struct AppleRemindersAccess: Codable, Sendable, Equatable {
    public var state: String
    public var problem: String?
    public var all: Bool
    public var lists: [List]

    public init(state: String, problem: String? = nil, all: Bool = false, lists: [List] = []) {
        self.state = state
        self.problem = problem
        self.all = all
        self.lists = lists
    }

    public struct List: Codable, Sendable, Equatable, Identifiable {
        public var id: String
        public var name: String
        public var account: String
        public var writable: Bool
        public var granted: Bool
        public var present: Bool

        public init(id: String, name: String, account: String = "", writable: Bool = true,
                    granted: Bool = false, present: Bool = true) {
            self.id = id
            self.name = name
            self.account = account
            self.writable = writable
            self.granted = granted
            self.present = present
        }
    }
}

public struct RemarkableStatus: Decodable, Sendable {
    public var installed: Bool
    public var paired: Bool
    public var problem: String?
    public var connectUrl: String
    public var client: String
    /// The status GET includes the instance switches. Pair and unpair return only the tablet's status.
    public var instances: [String: Bool]?
    public var said: String?
}

/// `GET|POST /access/<n>`: what the operator has granted an instance. Keys are said set or not, never their values.
public struct AccessResponse: Codable, Sendable, Equatable {
    public var instance: String
    public var folder: String?
    /// The shared folders in grant order. Older servers omit this field.
    public var folders: [SharedFolder]?
    /// Whether the server supports choosing write access for a shared folder.
    public var foldersWritable: Bool?
    /// After a folder grant: the folder it granted, as the server resolved it (label and path), whether new or already
    /// shared; what the composer's Folder… names in the message. Absent from every other answer and older servers.
    public var granted: SharedFolder?
    public var browser: Browser
    /// Access to the operator's open tabs, nil on older servers.
    public var browserTabs: BrowserTabs?
    /// Access to the operator's screen, nil on older servers.
    public var screen: Screen?
    public var webSearch: Bool
    public var telegram: Bool
    public var mail: [MailGrant]
    /// Labels chosen for the mail watch: an account listed is watched under these alone, one not listed under every
    /// label it reads. Absent before the server knew it.
    public var mailWatch: [MailWatch]?
    public var calendar: [CalendarGrant]
    public var drive: [DriveGrant]
    /// Documents the instance may propose changes to, nil on older servers.
    public var docs: [DocGrant]?
    public var archive: ArchiveAccess?
    public var chat: [ChatGrant]
    public var meetings: [MeetingGrant]?
    public var meetingsUnfiled: Bool?
    /// Whether the operator's Claude sessions may leave notes, nil on older servers.
    public var claudeNotes: Bool?
    /// Whether it may set reminders (shown in Reminders), nil on older servers.
    public var reminders: Bool?
    /// The operator's Apple Reminders lists on the server Mac, nil on older servers.
    public var appleReminders: AppleRemindersAccess?
    /// Whether it opens calendar event threads, nil on older servers.
    public var eventThreads: Bool?
    /// Whether an event's thread shows only once it has written something there, nil on older servers.
    public var eventThreadsQuiet: Bool?
    /// Whether it may see the operator's shared location, nil on older servers.
    public var location: Bool?
    /// The instance's confirmation setting, nil on older servers.
    public var askFirst: AskFirst?
    /// Requests allowed to repeat from a card, nil on older servers.
    public var allowances: Allowances?
    /// The instance's reMarkable grant and the tablet's pairing, nil on older servers.
    public var remarkable: RemarkableAccess?
    /// Whether it may print files of its folder on the server Mac's printers, nil on older servers.
    public var printing: Bool?
    /// The server Mac's printers, each with whether it may print there, then any granted one no longer on the Mac;
    /// nil on older servers (then `printing` is one switch).
    public var printers: [Printer]?
    /// Why the server Mac's printers could not be listed, nil when they were.
    public var printersProblem: String?
    /// Signal and WhatsApp on the server Mac, nil on older servers.
    public var messengers: [Messenger]?
    /// The operator's Shortcuts it may run on the server Mac, nil on older servers.
    public var shortcuts: [ShortcutGrant]?
    /// Every shortcut on the server Mac (empty when they could not be listed), nil on older servers.
    public var shortcutsAvailable: [Shortcut]?
    /// Why the server Mac's shortcuts could not be listed, nil when they were.
    public var shortcutsProblem: String?
    /// Tailnet hosts it may call through http_request, nil on older servers.
    public var tailnet: Tailnet?
    /// The hosts it may reach over SSH. The apps draw them from their own route (InstanceSSHStore).
    public var ssh: [SSHHost]?
    public var googleAccounts: [GoogleAccount]

    public struct AskFirst: Codable, Sendable, Equatable {
        public var on: Bool
        public var overreach: Bool
    }

    public struct Allowances: Codable, Sendable, Equatable {
        public var active: [Active]
        public var log: [Attempt]

        public struct Active: Codable, Sendable, Equatable, Identifiable {
            public var id: String
            public var app: String
            public var label: String
            public var detail: String
            public var created: Date
            public var expires: Date
            public var uses: Int
            public var used: Int
        }

        public struct Attempt: Codable, Sendable, Equatable {
            public var ts: Date
            public var id: String
            public var label: String
            public var allowed: Bool
            public var why: String
        }
    }

    public struct Messenger: Codable, Sendable, Equatable, Identifiable {
        public var app: String
        public var name: String
        public var state: String
        public var problem: String?
        public var all: Bool
        public var chats: [Grant]
        public var id: String { app }

        public struct Grant: Codable, Sendable, Equatable, Identifiable {
            public var id: String
            public var name: String
        }
    }

    public struct SharedFolder: Codable, Sendable, Equatable {
        public var label: String
        public var path: String
        public var write: Bool?
        public var readOnlyBecause: String? = nil
    }

    public struct Browser: Codable, Sendable, Equatable {
        /// The shared Chromium's Playwright version, nil when it is not installed.
        public var installed: String?
        /// Whether the instance's `run` tool is on: it browses from inside it.
        public var run: Bool
    }

    public struct BrowserTabs: Codable, Sendable, Equatable {
        public var on: Bool
        public var alone: Bool
        /// Whether the instance may act in browser tabs; false from an older server.
        public var act: Bool
        public var never: [String]
        public var linked: [LinkedBrowser]

        public init(on: Bool, alone: Bool, act: Bool = false, never: [String], linked: [LinkedBrowser]) {
            self.on = on
            self.alone = alone
            self.act = act
            self.never = never
            self.linked = linked
        }

        private enum CodingKeys: String, CodingKey {
            case on, alone, act, never, linked
        }

        public init(from decoder: any Decoder) throws {
            let fields = try decoder.container(keyedBy: CodingKeys.self)
            on = try fields.decode(Bool.self, forKey: .on)
            alone = try fields.decode(Bool.self, forKey: .alone)
            act = try fields.decodeIfPresent(Bool.self, forKey: .act) ?? false
            never = try fields.decode([String].self, forKey: .never)
            linked = try fields.decode([LinkedBrowser].self, forKey: .linked)
        }

        public struct LinkedBrowser: Codable, Sendable, Equatable {
            public var browser: String
            public var version: String
            public var allSites: Bool
            public var seen: Double
            /// The extension running there is too old to open pages; nil from an older server.
            public var outdated: Bool?
            /// Whether the extension running there can act in tabs; nil from an older server.
            public var canAct: Bool?
        }
    }

    public struct Screen: Codable, Sendable, Equatable {
        public var on: Bool
        public var alone: Bool
        public var never: [String]
        public var linked: [LinkedMac]

        public struct LinkedMac: Codable, Sendable, Equatable {
            public var device: String
            public var version: String
            public var permission: Bool
            public var seen: Double
        }
    }

    public struct MailGrant: Codable, Sendable, Equatable {
        public var account: String
        public var label: String
        public var draft: Bool
        public var all: Bool?

        public var isWholeMailbox: Bool { all == true || label == "*" }
    }

    public struct MailWatch: Codable, Sendable, Equatable {
        public var account: String
        public var label: String
    }

    public struct CalendarGrant: Codable, Sendable, Equatable {
        public var account: String
        public var calendar: String
        public var name: String
        public var write: Bool
    }

    public struct DriveGrant: Codable, Sendable, Equatable {
        public var account: String
        /// `own` (its own files) or `all` (also those shared with it).
        public var reach: String
    }

    public struct DocGrant: Codable, Sendable, Equatable {
        public var account: String
        public var file: String
        public var name: String
    }

    public struct ChatGrant: Codable, Sendable, Equatable {
        public var account: String
        /// Drafts it may write for the operator to send as himself, sent only on his request; nil on older servers.
        public var send: Bool?
        /// Sign its Chat messages; nil on older servers.
        public var signed: Bool? = nil

        public init(account: String, send: Bool? = nil) {
            self.account = account
            self.send = send
        }
    }

    public struct MeetingGrant: Codable, Sendable, Equatable {
        public var account: String
    }

    public struct ShortcutGrant: Codable, Sendable, Equatable {
        /// The shortcut's identifier: a grant survives a rename.
        public var id: String
        public var name: String
        /// False: no longer on the Mac; nil: the Mac's shortcuts could not be listed.
        public var present: Bool?
    }

    public struct Printer: Codable, Sendable, Equatable, Identifiable {
        public var name: String
        public var `default`: Bool
        public var state: String
        public var description: String?
        public var granted: Bool
        public var present: Bool
        public var id: String { name }

        public init(name: String, default isDefault: Bool = false, state: String = "idle", description: String? = nil,
                    granted: Bool = false, present: Bool = true) {
            (self.name, self.default, self.state, self.description, self.granted, self.present) =
                (name, isDefault, state, description, granted, present)
        }

        /// What a row shows: its description when CUPS has one, else its queue name.
        public var title: String { description?.isEmpty == false ? description! : name }
    }

    public struct Shortcut: Codable, Sendable, Equatable {
        public var id: String
        public var name: String
    }

    public struct Tailnet: Codable, Sendable, Equatable {
        public var hosts: [Host]
        public var notLive: [String]
        public var problem: String?
        public var editable: Bool

        public struct Host: Codable, Sendable, Equatable {
            public var host: String
            public var port: Int
            public var keys: [String]
        }
    }

    public struct GoogleAccount: Codable, Sendable, Equatable {
        public var alias: String
        public var address: String
        public var scopes: [String]
        /// The way to the scopes its login lacks, when it lacks any.
        public var fix: GoogleFix? = nil
    }
}

/// `POST /access/<n>`: one grant or its revocation. Only the
/// fields that grant takes are set; a nil one is not sent (the server refuses a field another grant takes).
public struct AccessGrant: Codable, Sendable, Equatable {
    /// `browser install` (900 s on the server) and the request around it.
    public static let browserTimeout: TimeInterval = 960

    public var grant: String
    public var action: String
    public var alias: String?
    public var what: String?
    public var all: Bool?
    public var writable: Bool?
    public private(set) var level: ArchiveLevel?
    public private(set) var everything: Bool?
    public var signed: Bool? = nil
    public private(set) var app: String?
    public private(set) var unfiled: Bool?

    public init(grant: String, action: String = "grant", alias: String? = nil, what: String? = nil, all: Bool? = nil,
                writable: Bool? = nil) {
        self.grant = grant
        self.action = action
        self.alias = alias
        self.what = what
        self.all = all
        self.writable = writable
    }

    public static func archive(section: String?, level: ArchiveLevel?) -> AccessGrant {
        archive(section: section, level: level, everything: false)
    }

    public static func archive(section: String?, level: ArchiveLevel?, everything: Bool) -> AccessGrant {
        var grant = AccessGrant(grant: "archive", action: level == nil ? "revoke" : "grant",
                                what: section, all: section == nil ? true : nil)
        grant.level = level
        grant.everything = everything && section == nil && level != nil ? true : nil
        return grant
    }

    /// With no mode specified, a new share is read-only and an existing share keeps its mode.
    public static func folder(_ path: String, writable: Bool? = nil) -> AccessGrant {
        AccessGrant(grant: "folder", what: path, writable: writable)
    }
    /// Stops sharing the folder identified by its path or label.
    public static func folderRevoke(_ pathOrLabel: String) -> AccessGrant {
        AccessGrant(grant: "folder", action: "revoke", what: pathOrLabel)
    }
    /// `browser install` when none is installed, then `tools <n> on run` when `run` is off.
    public static let browser = AccessGrant(grant: "browser")

    public static func browserTabs(on: Bool) -> AccessGrant {
        AccessGrant(grant: "browser_tabs", action: on ? "grant" : "revoke")
    }

    public static func browserTabsAlone(on: Bool) -> AccessGrant {
        AccessGrant(grant: "browser_tabs_alone", action: on ? "grant" : "revoke")
    }

    public static func browserAct(on: Bool) -> AccessGrant {
        AccessGrant(grant: "browser_act", action: on ? "grant" : "revoke")
    }

    public static func browserNever(_ host: String, action: String = "grant") -> AccessGrant {
        AccessGrant(grant: "browser_never", action: action, what: host)
    }
    public static func screen(on: Bool) -> AccessGrant {
        AccessGrant(grant: "screen", action: on ? "grant" : "revoke")
    }

    public static func screenAlone(on: Bool) -> AccessGrant {
        AccessGrant(grant: "screen_alone", action: on ? "grant" : "revoke")
    }

    public static func screenNever(_ bundle: String, action: String = "grant") -> AccessGrant {
        AccessGrant(grant: "screen_never", action: action, what: bundle)
    }

    /// With `writable`, grant drafts or revoke drafts only.
    public static func mail(alias: String, label: String, action: String = "grant", writable: Bool = false) -> AccessGrant {
        AccessGrant(grant: "mail", action: action, alias: alias, what: label, writable: writable ? true : nil)
    }

    public static func mailAll(alias: String, action: String = "grant", writable: Bool = false) -> AccessGrant {
        AccessGrant(grant: "mail", action: action, alias: alias, all: true, writable: writable ? true : nil)
    }

    /// Revoking without a label restores the watch to every readable label on the account.
    public static func mailWatch(alias: String, label: String? = nil, action: String = "grant") -> AccessGrant {
        AccessGrant(grant: "mail_watch", action: action, alias: alias, what: label)
    }

    /// `calendar <n> grant <alias> <id>`, and with `writable` `grant-write` on the same calendar; with `action`
    /// `revoke`, `calendar <n> revoke` (read and write both).
    public static func calendar(alias: String, id: String, writable: Bool, action: String = "grant") -> AccessGrant {
        AccessGrant(grant: "calendar", action: action, alias: alias, what: id, writable: writable ? true : nil)
    }
    /// `calendar <n> revoke-write <alias> <id>`: it keeps reading the calendar, no longer changes its events.
    public static func calendarWriteRevoked(alias: String, id: String) -> AccessGrant {
        AccessGrant(grant: "calendar", action: "revoke", alias: alias, what: id, writable: true)
    }
    /// `gdrive <n> grant <alias> [--all]`: its own files, or with `all` also the files shared with the account (a grant
    /// replaces the reach in force); with `action` `revoke`, `gdrive <n> revoke <alias>`.
    public static func drive(alias: String, all: Bool, action: String = "grant") -> AccessGrant {
        AccessGrant(grant: "drive", action: action, alias: alias, all: all && action == "grant" ? true : nil)
    }
    /// `gchat <n> grant|revoke <alias>`.
    /// `writable`: drafts the operator sends (`gchat grant-send`, which grants reading too); revoking with it keeps
    /// reading.
    public static func chat(alias: String, action: String = "grant", writable: Bool = false) -> AccessGrant {
        AccessGrant(grant: "chat", action: action, alias: alias, writable: writable ? true : nil)
    }

    /// `gchat <n> sign|unsign <alias>`.
    public static func chatSigned(alias: String, action: String = "grant") -> AccessGrant {
        var request = AccessGrant(grant: "chat", action: action, alias: alias)
        request.signed = true
        return request
    }

    /// `shortcuts <n> grant|revoke <id>`: the instance may run that one shortcut on the server Mac.
    /// One of the server Mac's printers, by its CUPS name.
    public static func printer(_ name: String, action: String = "grant") -> AccessGrant {
        AccessGrant(grant: "printer", action: action, what: name)
    }

    public static func shortcut(id: String, action: String = "grant") -> AccessGrant {
        AccessGrant(grant: "shortcut", action: action, what: id)
    }

    /// Grants or revokes every Apple Reminders list.
    public static func appleRemindersAll(action: String = "grant") -> AccessGrant {
        AccessGrant(grant: "apple_reminders", action: action, all: true)
    }

    /// Grants or revokes one Apple Reminders list by ID.
    public static func appleReminders(id: String, action: String = "grant") -> AccessGrant {
        AccessGrant(grant: "apple_reminders", action: action, what: id)
    }

    /// Grants or revokes one conversation by ID, or every conversation when no ID is given.
    public static func messenger(app: String, id: String? = nil, action: String = "grant") -> AccessGrant {
        var request = AccessGrant(grant: "messenger", action: action, what: id, all: id == nil ? true : nil)
        request.app = app
        return request
    }

    public static func tailnet(_ hostPort: String, action: String = "grant") -> AccessGrant {
        AccessGrant(grant: "tailnet", action: action, what: hostPort)
    }

    public static let tailnetOff = AccessGrant(grant: "tailnet", action: "revoke")

    /// `meetings grant|revoke <n> <alias>`.
    public static func meetings(alias: String, action: String = "grant") -> AccessGrant {
        AccessGrant(grant: "meetings", action: action, alias: alias)
    }

    public static func meetingsUnfiled(action: String = "grant") -> AccessGrant {
        var request = AccessGrant(grant: "meetings", action: action)
        request.unfiled = true
        return request
    }
}

/// `GET /setup/telegram/status/<n>` (and `POST /setup/telegram/pair/<n>`, which adds `code` and `minutes`): where the
/// instance's Telegram stands. `token`: it has a bot token; `bot`: the bot's username; `paired`: an account is paired
/// with SHAFT's bots (one for all), `account` naming it; `service`: the Telegram service runs (it has recorded itself);
/// `problem`: with a bot and no running service, why (launchd's words); `pairing`: a code is out.
public struct TelegramStatus: Codable, Sendable, Equatable {
    public var instance: String
    public var token: Bool
    public var bot: String?
    public var paired: Bool
    public var account: String?
    public var service: Bool
    public var problem: String?
    public var pairing: Bool
    /// The pairing answer only: the code to send the bot as `/pair <code>`, and how many minutes it lasts. Nil when an
    /// account is paired already.
    public var code: String?
    public var minutes: Int?

    public init(instance: String, token: Bool, bot: String? = nil, paired: Bool, account: String? = nil, service: Bool,
                problem: String? = nil, pairing: Bool = false, code: String? = nil, minutes: Int? = nil) {
        (self.instance, self.token, self.bot, self.paired, self.account) = (instance, token, bot, paired, account)
        (self.service, self.problem, self.pairing, self.code, self.minutes) = (service, problem, pairing, code, minutes)
    }

    /// The operator can talk with the instance there: a bot, a paired account, the service running.
    public var ready: Bool { token && paired && service }
}

/// `GET /google/<alias>/labels`.
public struct GoogleLabels: Codable, Sendable, Equatable {
    public var alias: String
    public var labels: [String]
}

/// `GET /google/<alias>/calendars`, primary first.
public struct GoogleCalendars: Codable, Sendable, Equatable {
    public var alias: String
    public var calendars: [Calendar]

    public struct Calendar: Codable, Sendable, Equatable, Identifiable {
        public var id: String
        public var title: String
        public var primary: Bool
        public var access: String
    }
}

/// `GET /messengers/<app>/chats`, most recent first.
public struct MessengerChats: Codable, Sendable, Equatable {
    public var app: String
    public var chats: [Chat]

    public struct Chat: Codable, Sendable, Equatable, Identifiable {
        public var id: String
        public var name: String
        public var kind: String
        public var last: String?
    }
}

/// An instance's stored keys and logins (metadata only).
public struct InstanceKeys: Codable, Sendable, Equatable {
    public var keys: [InstanceKey]
    public var warning: String?

    public init(keys: [InstanceKey]) {
        self.keys = keys
    }
}

public struct InstanceKeyCloud: Codable, Sendable, Equatable {
    public struct Action: Codable, Sendable, Equatable {
        public var name: String
        public var kind: String
        public var about: String
        public var sends: String
        public var unsure: Bool
    }

    public struct Device: Codable, Sendable, Equatable, Identifiable {
        public var id: String
        public var name: String
        public var allowed: Bool
    }

    public var servers: [String]
    /// Everything sent besides the actions' messages, a line each.
    public var wire: [String]
    public var actions: [Action]
    public var devices: [Device]
    public var commands: Bool
}

public struct InstanceKeyLogin: Codable, Sendable, Equatable {
    public struct Code: Codable, Sendable, Equatable {
        public var sends: Bool
        public var sent: Bool
    }

    public var state: String
    public var needs: [String]
    public var uses: [String]
    public var digest: String
    public var hosts: [String]
    public var url: String?
    public var problem: String?
    public var cloud: InstanceKeyCloud?
    public var code: Code?
    public var account: String?

    private enum CodingKeys: String, CodingKey {
        case state, needs, uses, digest, hosts, url, problem, cloud, code, account
    }

    public init(from decoder: any Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        state = try fields.decode(String.self, forKey: .state)
        needs = try fields.decode([String].self, forKey: .needs)
        uses = try fields.decode([String].self, forKey: .uses)
        digest = try fields.decode(String.self, forKey: .digest)
        hosts = try fields.decode([String].self, forKey: .hosts)
        url = try fields.decodeIfPresent(String.self, forKey: .url)
        problem = try fields.decodeIfPresent(String.self, forKey: .problem)
        code = try? fields.decodeIfPresent(Code.self, forKey: .code)
        account = try? fields.decodeIfPresent(String.self, forKey: .account)
        do {
            cloud = try fields.decodeIfPresent(InstanceKeyCloud.self, forKey: .cloud)
        } catch {
            digest = ""   // nothing is approved that this app cannot show; the row stays
        }
    }
}

public struct InstanceKeyAccount: Codable, Sendable, Equatable {
    public var state: String

    public init(state: String) {
        self.state = state
    }
}

/// Revealed credentials for one instance-created account (`POST /app/v1/keys/<n>/reveal`).
/// Decoded on demand only: never `Encodable`, never persisted, and redacted in string descriptions.
public struct InstanceAccountSecret: Decodable, Sendable, Equatable, CustomStringConvertible,
                                     CustomDebugStringConvertible {
    public let name: String
    public let username: String
    public let password: String

    public init(name: String, username: String, password: String) {
        self.name = name
        self.username = username
        self.password = password
    }

    public var description: String { "InstanceAccountSecret(\(name), redacted)" }
    public var debugDescription: String { description }
}

public struct InstanceKey: Codable, Sendable, Equatable, Identifiable {
    public var name: String
    /// `"key"`, `"google"`, `"login"` or `"account"` (future kinds still decode).
    public var kind: String
    public var hosts: [String]
    public var header: String
    public var scheme: String
    public var address: String?
    public var created: String?
    public var login: InstanceKeyLogin?
    public var account: InstanceKeyAccount?

    public var id: String { name }
    public var isGoogle: Bool { kind == "google" }
    public var isLogin: Bool { kind == "login" }
    public var isAccount: Bool { kind == "account" }

    public init(name: String, kind: String = "key", hosts: [String] = [], header: String = "Authorization",
                scheme: String = "Bearer", address: String? = nil, created: String? = nil) {
        self.name = name
        self.kind = kind
        self.hosts = hosts
        self.header = header
        self.scheme = scheme
        self.address = address
        self.created = created
    }

    private enum CodingKeys: String, CodingKey {
        case name, kind, hosts, header, scheme, address, created, login, account
    }

    public init(from decoder: any Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        name = try fields.decode(String.self, forKey: .name)
        kind = try fields.decodeIfPresent(String.self, forKey: .kind) ?? "key"
        hosts = try fields.decodeIfPresent([String].self, forKey: .hosts) ?? []
        header = try fields.decodeIfPresent(String.self, forKey: .header) ?? "Authorization"
        scheme = try fields.decodeIfPresent(String.self, forKey: .scheme) ?? "Bearer"
        address = try fields.decodeIfPresent(String.self, forKey: .address)
        created = try fields.decodeIfPresent(String.self, forKey: .created)
        login = try? fields.decodeIfPresent(InstanceKeyLogin.self, forKey: .login)   // one odd row never hides the list
        account = try? fields.decodeIfPresent(InstanceKeyAccount.self, forKey: .account)
    }
}

/// `GET|POST /orders/<n>` and `POST /orders/<n>/drop`: an instance's standing orders, in force and dropped recently.
public struct StandingOrders: Codable, Sendable, Equatable {
    public var orders: [StandingOrder]
    public var dropped: [StandingOrder]
    public var maxText: Int
    public var maxOrders: Int

    public init(orders: [StandingOrder] = [], dropped: [StandingOrder] = [],
                maxText: Int = 1000, maxOrders: Int = 40) {
        self.orders = orders
        self.dropped = dropped
        self.maxText = maxText
        self.maxOrders = maxOrders
    }

    private enum CodingKeys: String, CodingKey {
        case orders, dropped, maxText, maxOrders
    }

    public init(from decoder: any Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        orders = try fields.decodeIfPresent([StandingOrder].self, forKey: .orders) ?? []
        dropped = try fields.decodeIfPresent([StandingOrder].self, forKey: .dropped) ?? []
        maxText = try fields.decodeIfPresent(Int.self, forKey: .maxText) ?? 1000
        maxOrders = try fields.decodeIfPresent(Int.self, forKey: .maxOrders) ?? 40
    }
}

public struct StandingOrder: Codable, Sendable, Equatable, Identifiable {
    public var id: String
    public var text: String
    /// `"operator"` or `"instance"` (unknown future values still decode without failing the list).
    public var by: String
    public var addedAt: Date?
    public var refusals: Int
    public var droppedAt: Date?
    /// `"operator"`, `"instance"`, or `nil` (in force, or an older row treated as `"operator"`).
    public var droppedBy: String?
    public var asked: String
    public var replacedBy: String?

    public init(id: String, text: String, by: String = "operator", addedAt: Date? = nil, refusals: Int = 0,
                droppedAt: Date? = nil, droppedBy: String? = nil, asked: String = "", replacedBy: String? = nil) {
        self.id = id
        self.text = text
        self.by = by
        self.addedAt = addedAt
        self.refusals = refusals
        self.droppedAt = droppedAt
        self.droppedBy = droppedBy
        self.asked = asked
        self.replacedBy = replacedBy
    }

    private enum CodingKeys: String, CodingKey {
        case id, text, by, addedAt, refusals, droppedAt, droppedBy, asked, replacedBy
    }

    public init(from decoder: any Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        id = try fields.decode(String.self, forKey: .id)
        text = try fields.decode(String.self, forKey: .text)
        by = try fields.decodeIfPresent(String.self, forKey: .by) ?? "operator"
        addedAt = try? fields.decodeIfPresent(Date.self, forKey: .addedAt)
        refusals = try fields.decodeIfPresent(Int.self, forKey: .refusals) ?? 0
        droppedAt = try? fields.decodeIfPresent(Date.self, forKey: .droppedAt)
        droppedBy = try fields.decodeIfPresent(String.self, forKey: .droppedBy)
        asked = try fields.decodeIfPresent(String.self, forKey: .asked) ?? ""
        replacedBy = try fields.decodeIfPresent(String.self, forKey: .replacedBy)
    }
}

/// `GET /urgent-alerts/<n>` and `POST /urgent-alerts/<n>/cancel`: an instance's urgent alerts, in force and ended
/// recently, with each paired device's Time Sensitive Notifications status.
public struct UrgentAlerts: Codable, Sendable, Equatable {
    public struct Device: Codable, Sendable, Equatable, Identifiable {
        public var device: String
        public var name: String
        public var platform: String
        /// `"enabled"`, `"disabled"`, `"unsupported"` or `"unknown"` (future values decode cleanly).
        public var timeSensitive: String

        public var id: String { device }

        public init(device: String, name: String, platform: String, timeSensitive: String = "unknown") {
            self.device = device
            self.name = name
            self.platform = platform
            self.timeSensitive = timeSensitive
        }

        private enum CodingKeys: String, CodingKey {
            case device, name, platform, timeSensitive
        }

        public init(from decoder: any Decoder) throws {
            let fields = try decoder.container(keyedBy: CodingKeys.self)
            device = try fields.decode(String.self, forKey: .device)
            name = try fields.decodeIfPresent(String.self, forKey: .name) ?? ""
            platform = try fields.decodeIfPresent(String.self, forKey: .platform) ?? ""
            timeSensitive = try fields.decodeIfPresent(String.self, forKey: .timeSensitive) ?? "unknown"
        }
    }

    public var alerts: [UrgentAlert]
    public var ended: [UrgentAlert]
    public var devices: [Device]

    public init(alerts: [UrgentAlert] = [], ended: [UrgentAlert] = [], devices: [Device] = []) {
        self.alerts = alerts
        self.ended = ended
        self.devices = devices
    }

    private enum CodingKeys: String, CodingKey {
        case alerts, ended, devices
    }

    public init(from decoder: any Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        alerts = try fields.decodeIfPresent([UrgentAlert].self, forKey: .alerts) ?? []
        ended = try fields.decodeIfPresent([UrgentAlert].self, forKey: .ended) ?? []
        devices = try fields.decodeIfPresent([Device].self, forKey: .devices) ?? []
    }
}

public struct UrgentAlert: Codable, Sendable, Equatable, Identifiable {
    public var id: String
    public var event: String
    public var words: [String]
    public var asked: String
    public var createdAt: Date?
    public var expiresAt: Date?
    public var endedAt: Date?
    /// `"operator"`, `"instance"`, `"expired"`, or `nil` while in force (future values decode cleanly).
    public var endedBy: String?
    public var sentCount: Int
    public var lastSentAt: Date?

    public init(id: String, event: String, words: [String] = [], asked: String = "",
                createdAt: Date? = nil, expiresAt: Date? = nil, endedAt: Date? = nil,
                endedBy: String? = nil, sentCount: Int = 0, lastSentAt: Date? = nil) {
        self.id = id
        self.event = event
        self.words = words
        self.asked = asked
        self.createdAt = createdAt
        self.expiresAt = expiresAt
        self.endedAt = endedAt
        self.endedBy = endedBy
        self.sentCount = sentCount
        self.lastSentAt = lastSentAt
    }

    private enum CodingKeys: String, CodingKey {
        case id, event, words, asked, createdAt, expiresAt, endedAt, endedBy, sentCount, lastSentAt
    }

    public init(from decoder: any Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        id = try fields.decode(String.self, forKey: .id)
        event = try fields.decode(String.self, forKey: .event)
        words = try fields.decodeIfPresent([String].self, forKey: .words) ?? []
        asked = try fields.decodeIfPresent(String.self, forKey: .asked) ?? ""
        createdAt = try? fields.decodeIfPresent(Date.self, forKey: .createdAt)
        expiresAt = try? fields.decodeIfPresent(Date.self, forKey: .expiresAt)
        endedAt = try? fields.decodeIfPresent(Date.self, forKey: .endedAt)
        endedBy = try fields.decodeIfPresent(String.self, forKey: .endedBy)
        sentCount = try fields.decodeIfPresent(Int.self, forKey: .sentCount) ?? 0
        lastSentAt = try? fields.decodeIfPresent(Date.self, forKey: .lastSentAt)
    }
}
