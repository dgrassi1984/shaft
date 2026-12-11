import Foundation

extension APIClient {
    public func linkedBrowsers() async throws -> [AccessResponse.BrowserTabs.LinkedBrowser] {
        let response: BrowserList = try await get("/app/v1/browser")
        return response.browsers
    }

    public func linkBrowser(host: String, browser: String, version: String, allSites: Bool) async throws {
        let path = "/app/v1/browser/link"
        let body = BrowserLinkBody(host: host, browser: browser, version: version, allSites: allSites)
        let _: BrowserAcknowledgement = try await post(path, json: body, timeout: 15)
    }

    public func browserWork(host: String) async throws -> Data {
        let path = "/app/v1/browser/work"
        var request = makeRequest("GET", path, query: [.init(name: "host", value: host), .init(name: "wait", value: "25")])
        request.timeoutInterval = 35
        let (data, _) = try await send(request, path: path)
        return data
    }

    public func answerBrowser(_ json: Data) async throws {
        let path = "/app/v1/browser/answer"
        var request = makeRequest("POST", path)
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = json
        request.timeoutInterval = 15
        _ = try await send(request, path: path)
    }

    private struct BrowserLinkBody: Encodable {
        let host: String
        let browser: String
        let version: String
        let allSites: Bool
    }

    private struct BrowserAcknowledgement: Decodable {
        let ok: Bool
    }

    private struct BrowserList: Decodable {
        let browsers: [AccessResponse.BrowserTabs.LinkedBrowser]
    }
}
