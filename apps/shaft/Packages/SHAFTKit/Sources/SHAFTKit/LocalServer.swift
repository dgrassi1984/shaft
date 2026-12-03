import Foundation

/// Whether the paired server runs on this very Mac, whatever address the pairing uses. A loopback pairing is; a pairing
/// over the tailnet is when `/version` names a loopback port (`local_port`, `local_id`: SHAFT_WEB_LOCAL on) and
/// `<port>/app/v1/local`, asked without a bearer, answers that same id. Only then does the bearer go to that port, so
/// whatever else listens there (the server being on another Mac) never receives it.
///
/// Bug 2026-11-25: Server keys never showed on a Mac paired over the tailnet with its own server. Bug 2026-12-03: the
/// same Mac's Folder… (composer and Settings → Access) showed the server-path field instead of the folder picker,
/// because both asked only whether the pairing's address was loopback (the Mac app pairs at its tailnet address).
public enum LocalServer {
    /// A client for the session's server at its loopback port, with the session's bearer, or nil when the server is
    /// not this Mac's (or says nothing of a loopback path). `host` and `transport` are the tests' stand-ins for
    /// 127.0.0.1 and the network.
    public static func loopback(credential: ServerCredential, client: APIClient, host: String = "127.0.0.1",
                                transport: URLSession = .shared) async -> APIClient? {
        guard let said = try? await client.version(), let port = said.localPort, (1...65535).contains(port),
              let id = said.localId, !id.isEmpty,
              let url = URL(string: "http://\(host):\(port)") else { return nil }
        var request = URLRequest(url: url.appending(path: "app/v1/local"))     // no Authorization header
        request.timeoutInterval = 5
        guard let (data, response) = try? await transport.data(for: request),
              (response as? HTTPURLResponse)?.statusCode == 200,
              (try? SHAFTJSON.decoder().decode(LocalIdentity.self, from: data))?.localId == id else { return nil }
        var local = credential
        local.baseURL = url
        return APIClient(credential: local, session: transport)
    }

    /// The server is this Mac's: a loopback pairing at once, any other when the loopback probe finds the same server.
    /// A folder path picked here then names the same folder on the server.
    public static func isThisMac(_ client: APIClient, host: String = "127.0.0.1",
                                 transport: URLSession = .shared) async -> Bool {
        if PairingLoss.isLoopback(client.credential.baseURL) { return true }
        return await loopback(credential: client.credential, client: client, host: host, transport: transport) != nil
    }

    private struct LocalIdentity: Decodable { let localId: String }
}
