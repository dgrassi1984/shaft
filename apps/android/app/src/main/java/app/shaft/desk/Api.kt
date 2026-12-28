package app.shaft.desk

import java.io.File
import java.io.IOException
import java.util.UUID
import java.util.concurrent.TimeUnit
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import org.json.JSONArray
import org.json.JSONObject

/** A refusal from the server (§1.5), with its plain-English message for the screen. */
class ApiError(val status: Int, val code: String, override val message: String) : IOException(message)

/** The link `shaft web pair` prints: `https://<mac>.<tailnet>.ts.net:8444/pair?t=<token>` (§2). */
object PairLink {
    /** A pairing link taken apart: the server's base URL (everything before `/pair`) and the link rebuilt from it. */
    data class Parsed(val base: String, val link: String)

    /**
     * The link, read strictly: https, a host and no user name or password in it, the path `/pair` and a `t` token.
     * Anything else is refused rather than guessed at. `http` only with `allowLoopbackHttp`, and then only to this
     * device's own loopback (the DevServer fixture through `adb reverse`), never another host.
     */
    fun parse(text: String, allowLoopbackHttp: Boolean = false): Parsed? {
        val uri = try { java.net.URI(text.trim()) } catch (_: Exception) { return null }
        val host = uri.host ?: return null
        if (uri.rawUserInfo != null || uri.path != "/pair" || uri.rawFragment != null) return null
        val token = uri.rawQuery?.split('&')?.firstOrNull { it.startsWith("t=") }?.removePrefix("t=") ?: return null
        if (token.isEmpty() || !token.all { it.isLetterOrDigit() || it == '-' || it == '_' }) return null
        when (uri.scheme) {
            "https" -> {}
            "http" -> if (!allowLoopbackHttp || host !in setOf("127.0.0.1", "localhost")) return null
            else -> return null
        }
        val base = "${uri.scheme}://$host" + (if (uri.port > 0) ":${uri.port}" else "")
        return Parsed(base, "$base/pair?t=$token")
    }
}

class Api(private val pairing: Pairing?, private val base: String = pairing?.baseUrl ?: "") {
    private val json = "application/json; charset=utf-8".toMediaType()

    private fun request(path: String): Request.Builder {
        val b = Request.Builder().url("$base/app/v1$path")
        pairing?.let { b.header("Authorization", it.bearer) }
        return b
    }

    private fun check(r: Response): Response {
        if (r.isSuccessful || r.code == 304) return r
        val body = r.body.string()
        r.close()
        val (code, message) = Parse.error(body) ?: Pair("http", "The server answered ${r.code}.")
        throw ApiError(r.code, code, message)
    }

    private fun call(req: Request, client: OkHttpClient = HTTP): String =
        check(client.newCall(req).execute()).use { it.body.string() }

    private fun post(path: String, body: JSONObject): String =
        call(request(path).post(body.toString().toRequestBody(json)).build())

    // -- pairing (§2) ---------------------------------------------------------------------------------------------
    fun pair(link: String): Pairing {
        val out = JSONObject(post("/pair", JSONObject().put("link", link).put("platform", "android")))
        return Pairing(base, out.getString("device"), out.getString("secret"), out.optString("name"))
    }

    fun unpair() { post("/unpair", JSONObject()) }

    // -- conditional reads: (body or null when unchanged, etag) ----------------------------------------------------
    fun conditional(path: String, etag: String?): Pair<String?, String?> {
        val b = request(path).get()
        etag?.let { b.header("If-None-Match", it) }
        check(HTTP.newCall(b.build()).execute()).use { r ->
            if (r.code == 304) return Pair(null, etag)
            return Pair(r.body.string(), r.header("ETag"))
        }
    }

    fun get(path: String): String = call(request(path).get().build())

    // -- answers (§6, §24) ----------------------------------------------------------------------------------------
    fun answer(instance: String, cid: String, file: String, picked: List<Int>, other: String?) {
        val body = JSONObject().put("cid", cid).put("file", file).put("picked", JSONArray(picked))
            .put("mid", mid()).put("surface", JSONObject(SURFACE))
        if (!other.isNullOrBlank()) body.put("other", other)
        post("/chat/${instance}/answer", body)
    }

    fun approval(id: String, action: String): String = post("/approvals/$id/$action", JSONObject())

    // -- push-to-talk (§28, §6, §6.1, §6.3) ---------------------------------------------------------------------
    fun transcribeWarm() { call(request("/transcribe/warm").post(ByteArray(0).toRequestBody()).build()) }

    fun transcribe(wav: ByteArray, language: String, instance: String?): String {
        val form = MultipartBody.Builder().setType(MultipartBody.FORM)
            .addFormDataPart("file", "clip.wav", wav.toRequestBody("audio/wav".toMediaType()))
            .addFormDataPart("language", language)
        instance?.let { form.addFormDataPart("instance", it) }
        val out = call(request("/transcribe").post(form.build()).build(), SLOW)
        return JSONObject(out).optString("text").trim()
    }

    /** A spoken turn to Main, now (§6): the reply starts before this answers, so the stream has it. */
    fun sendVoice(instance: String, text: String): String {
        val form = MultipartBody.Builder().setType(MultipartBody.FORM)
            .addFormDataPart("cid", "from").addFormDataPart("text", text).addFormDataPart("mid", mid())
            .addFormDataPart("mode", "now").addFormDataPart("voice", "1")
            .addFormDataPart("surface", SURFACE)
        return JSONObject(call(request("/chat/$instance/send").post(form.build()).build())).optString("said")
    }

    /** The reply's events, in order, until `end` (§6.1). `onEvent` returning false stops early. */
    fun stream(instance: String, onEvent: (StreamEvent) -> Boolean) {
        val req = request("/chat/$instance/stream").header("Accept", "text/event-stream").get().build()
        check(STREAM.newCall(req).execute()).use { r ->
            val source = r.body.source()
            val parser = SseParser()
            while (true) {
                val line = source.readUtf8Line() ?: return
                val ev = parser.line(line) ?: continue
                val e = Parse.streamEvent(ev.data)
                if (!onEvent(e) || e.type == "end") return
            }
        }
    }

    fun voices(instance: String): String = get("/voices/$instance")

    /** Raw 16-bit mono PCM as the server makes it, and its sample rate (§6.3). */
    fun speech(voice: String, text: String, onPcm: (sampleRate: Int, chunk: ByteArray, n: Int) -> Unit) {
        val body = JSONObject().put("voice", voice).put("text", text)
        val req = request("/speech").post(body.toString().toRequestBody(json)).build()
        check(STREAM.newCall(req).execute()).use { r ->
            val rate = r.header("X-Shaft-Sample-Rate")?.toIntOrNull() ?: 24_000
            val input = r.body.byteStream()
            val buf = ByteArray(8192)
            while (true) {
                val n = input.read(buf)
                if (n < 0) break
                onPcm(rate, buf, n)
            }
        }
    }

    // -- meetings (§20) -------------------------------------------------------------------------------------------
    /** Creates the meeting: (id, chunk size). */
    fun meetingCreate(started: String, ended: String, device: String, size: Long): Pair<String, Int> {
        val body = JSONObject().put("mode", "inperson").put("started", started).put("ended", ended)
            .put("device", device).put("ext", "m4a").put("expected_size", size)
            .put("sidecar", JSONObject().put("source", "android desk"))
        val out = JSONObject(post("/meetings", body))
        return Pair(out.getString("id"), out.getInt("chunk_size"))
    }

    fun meetingReceived(id: String): Pair<Set<Int>, Int> {
        val out = JSONObject(get("/meetings/$id/upload"))
        val got = out.getJSONArray("received")
        return Pair((0 until got.length()).map { got.getInt(it) }.toSet(), out.getInt("chunk_size"))
    }

    fun meetingChunk(id: String, index: Int, bytes: ByteArray) {
        val body = bytes.toRequestBody("application/octet-stream".toMediaType())
        call(request("/meetings/$id/chunk/$index").put(body).build(), SLOW)
    }

    fun meetingFinish(id: String, file: File, chunks: Int) {
        post("/meetings/$id/finish", JSONObject().put("size", file.length()).put("sha256", Chunks.sha256(file))
            .put("chunks", chunks))
    }

    companion object {
        private const val SURFACE = """{"on":"android","can":["cards"]}"""

        fun mid(): String = UUID.randomUUID().toString().lowercase()

        val HTTP: OkHttpClient = OkHttpClient.Builder()
            .connectTimeout(10, TimeUnit.SECONDS).readTimeout(30, TimeUnit.SECONDS).build()
        val SLOW: OkHttpClient = HTTP.newBuilder().readTimeout(90, TimeUnit.SECONDS)
            .writeTimeout(90, TimeUnit.SECONDS).build()
        // the stream writes a keepalive every 2 s (§6.1); speech streams as it is made
        val STREAM: OkHttpClient = HTTP.newBuilder().readTimeout(30, TimeUnit.SECONDS).build()
    }
}
