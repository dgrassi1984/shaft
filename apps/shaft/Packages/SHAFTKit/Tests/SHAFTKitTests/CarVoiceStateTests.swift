import Foundation
@testable import SHAFTKit
import Testing

/// What CarPlay's voice screen shows of a session, and which instances its list offers.
struct CarVoiceStateTests {
    @Test func startingUntilTheSessionRuns() {
        #expect(CarVoiceState(running: false, session: .listening, muted: false) == .starting)
        #expect(CarVoiceState(running: true, session: nil, muted: false) == .starting)
        #expect(CarVoiceState(running: true, session: .idle, muted: false) == .starting)
        #expect(CarVoiceState(running: true, session: .ended, muted: true) == .starting)
    }

    @Test func eachSessionStateHasItsCarState() {
        #expect(CarVoiceState(running: true, session: .listening, muted: false) == .listening)
        #expect(CarVoiceState(running: true, session: .userTalking, muted: false) == .listening)
        #expect(CarVoiceState(running: true, session: .thinking, muted: false) == .thinking)
        #expect(CarVoiceState(running: true, session: .speaking, muted: false) == .speaking)
    }

    /// The muted state's button is Unmute: a muted session must show it even while the instance speaks, or the
    /// speaking state's Mute would leave no way to unmute.
    @Test func mutedWinsWhileRunning() {
        for session in [VoiceState.listening, .userTalking, .thinking, .speaking] {
            #expect(CarVoiceState(running: true, session: session, muted: true) == .muted)
        }
    }

    @Test func atMostFiveStatesEachWithAShortTitle() {
        #expect(CarVoiceState.allCases.count <= 5)
        for state in CarVoiceState.allCases {
            let titles = state.titles(name: "Example")
            #expect(titles.count == 2)
            #expect(titles[0].count > titles[1].count)          // longest first
        }
        #expect(!CarVoiceState.starting.canMute)
        #expect(CarVoiceState.muted.canMute)
        // A pending manual turn can still be sent while muted.
        #expect(CarVoiceState.allCases.filter(\.canSend) == [.listening, .muted])
        // Add while thinking or speaking. Send and Add share an action slot.
        #expect(CarVoiceState.allCases.filter(\.canAdd) == [.thinking, .speaking])
    }

    @Test func muteStaysBesideAddAndSendWithTwoButtons() {
        for room in [2, 3] {
            #expect(CarVoiceState.thinking.actions(room: room) == [.mute, .add])
            #expect(CarVoiceState.speaking.actions(room: room) == [.mute, .add])
            #expect(CarVoiceState.listening.actions(room: room) == [.mute, .send])
            #expect(CarVoiceState.muted.actions(room: room) == [.mute, .send])
            #expect(CarVoiceState.starting.actions(room: room).isEmpty)
        }
        #expect(CarVoiceState.thinking.actions(room: 1) == [.add])
        #expect(CarVoiceState.listening.actions(room: 1) == [.send])
        #expect(CarVoiceState.muted.actions(room: 1) == [.send])
        #expect(CarVoiceState.thinking.actions(room: 0).isEmpty)
        #expect(CarVoiceState.thinking.actions(room: -1).isEmpty)
    }

    @Test(arguments: [0, 1, 2, 3], [false, true])
    func issue558BarKeepsEndAndMuteReachable(room: Int, hasRoute: Bool) {
        let layout = CarVoiceState.barItems(room: room, hasRoute: hasRoute)
        if room < 2 {
            #expect(layout.leading == [.end, .mute])
            #expect(layout.trailing == [.language, hasRoute ? .route : .sendMode])
        } else {
            #expect(layout.leading == (hasRoute ? [.end, .route] : [.end]))
            #expect(layout.trailing == [.language, .sendMode])
        }
        #expect(layout.leading.count <= 2)
        #expect(layout.trailing.count <= 2)
        let bar = layout.leading + layout.trailing
        #expect(bar.contains(.end))
        for state in CarVoiceState.allCases where state.canMute {
            #expect(bar.contains(.mute) || state.actions(room: room).contains(.mute))
        }
    }

    @Test func onlyVoiceInstancesInServerOrder() throws {
        let json = """
        {"instances":[
        {"name":"b","state":"idle","since":"","model":"","usd_today":0,"line":"","last":null,"replying":false,
         "unread":false,"next_cycle":"","voice_mode":"on"},
        {"name":"a","state":"idle","since":"","model":"","usd_today":0,"line":"","last":null,"replying":false,
         "unread":false,"next_cycle":"","voice_mode":"off"},
        {"name":"c","state":"idle","since":"","model":"","usd_today":0,"line":"","last":null,"replying":false,
         "unread":false,"next_cycle":"","voice_mode":"on"}],"badge":0}
        """
        let list = try SHAFTJSON.decoder().decode(InstancesResponse.self, from: Data(json.utf8))
        #expect(CarVoiceState.voiceInstances(list.instances) == ["b", "c"])
    }
}
