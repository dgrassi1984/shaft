import Foundation
import Testing
@testable import SHAFTKit

struct SharedItemsTests {
    @Test func textOnly() {
        let content = SharedItems([.text("Hello")])
        #expect(content.text == "> Hello")
        #expect(content.files.isEmpty)
        #expect(content.isSendable)
    }

    @Test func urlOnly() throws {
        let url = try #require(URL(string: "https://example.com/a?q=1"))
        #expect(SharedItems([.url(url)]).text == "https://example.com/a?q=1")
    }

    @Test func notePrecedesTextAndURLInHostOrder() throws {
        let url = try #require(URL(string: "https://example.com"))
        #expect(SharedItems([.text("Read this"), .url(url)], note: "My note").text
                == "My note\n> Read this\nhttps://example.com")
    }

    @Test func imageAndText() {
        let image = OutgoingFile(name: "image.jpg", mimeType: "image/jpeg", fileURL: URL(filePath: "/tmp/image.jpg"))
        let content = SharedItems([.file(image), .text("Look")])
        #expect(content.text == "> Look")
        #expect(content.files == [image])
        #expect(content.isSendable)
    }

    @Test func severalFilesKeepNamesTypesAndOrder() {
        let files = ["report.pdf", "movie.mov", "data.csv"].map {
            OutgoingFile(name: $0, mimeType: MultipartForm.mimeType(for: $0), fileURL: URL(filePath: "/tmp/\($0)"))
        }
        let content = SharedItems(files.map { .file($0) })
        #expect(content.files == files)
        #expect(content.text.isEmpty)
        #expect(content.isSendable)
    }

    @Test func emptyAndWhitespaceCannotSend() {
        #expect(!SharedItems([]).isSendable)
        #expect(!SharedItems([.text(" \n")], note: " \n").isSendable)
        #expect(SharedItems([], note: "A note").isSendable)
    }

    @Test func attachmentWithoutMessageTextCanSend() {
        let file = OutgoingFile(name: "report.pdf", mimeType: "application/pdf", fileURL: URL(filePath: "/tmp/report.pdf"))
        let content = SharedItems([.file(file)], note: " \n")
        #expect(content.isSendable)
        #expect(content.text.isEmpty)
        #expect(content.files == [file])
    }

    @Test func unsupportedItemsHaveAMessageAndCannotSendAlone() {
        let content = SharedItems([.unsupported("item 1 (unsupported type)")])
        #expect(content.unsupportedMessages == ["Could not share item 1 (unsupported type)."])
        #expect(!content.isSendable)
        let mixed = SharedItems([.text("Hello"), .unsupported("item 2")])
        #expect(mixed.isSendable)
        #expect(mixed.unsupportedMessages == ["Could not share item 2."])
    }

    @Test func tooManyFilesCannotSend() {
        let files = (1...11).map { index in
            SharedItem.file(OutgoingFile(name: "file-\(index).jpg", mimeType: "image/jpeg",
                                         fileURL: URL(filePath: "/tmp/file-\(index).jpg")))
        }
        let content = SharedItems(files, note: "Photos")
        let message = "SHAFT takes up to 10 files at a time; you shared 11."
        #expect(SharedItems.fileCountMessage(files.count) == message)
        #expect(content.refusalMessages == [message])
        #expect(!content.isSendable)
        #expect(SharedItems(Array(files.prefix(10))).isSendable)
        #expect(SharedItems.fileCountMessage(10) == nil)
    }

    @Test func fileSizeLimitIsInclusive() throws {
        let name = "large.mov"
        let limit = 20 * 1024 * 1024
        let message = try #require(SharedItems.fileSizeMessage(name: name, bytes: limit + 1))
        #expect(message == "large.mov is larger than 20 MB.")
        let content = SharedItems([.refused(message)], note: "Video")
        #expect(content.refusalMessages == [message])
        #expect(!content.isSendable)
        #expect(SharedItems.fileSizeMessage(name: name, bytes: limit) == nil)
        let file = OutgoingFile(name: name, mimeType: "video/quicktime", fileURL: URL(filePath: "/tmp/large.mov"))
        #expect(SharedItems([.file(file)]).isSendable)
    }
}
