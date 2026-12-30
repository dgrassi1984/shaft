import Testing
@testable import SHAFTKit

struct AttachmentPreviewURLTests {
    @Test func addsPreviewToChatFile() {
        let url = "/app/v1/file/chat/web-3f9a1c0d7e2b4a65/0/0"
        #expect(APIClient.attachmentPreviewURL(url, pixels: 660) == url + "?preview=660")
    }

    @Test func keepsEscapedPathAndQueryWhenReplacingPreview() {
        let path = "/app/v1/file/message/file%20name.md/0"
        let url = path + "?name=a%2Bb%26c%3Dd&preview=120&flag#page"
        let expected = path + "?name=a%2Bb%26c%3Dd&flag&preview=440#page"
        #expect(APIClient.attachmentPreviewURL(url, pixels: 440) == expected)
    }
}
