package app.shaft.desk

import java.io.File
import javax.xml.parsers.DocumentBuilderFactory
import javax.xml.xpath.XPathConstants
import javax.xml.xpath.XPathFactory
import org.junit.Assert.assertTrue
import org.junit.Test
import org.w3c.dom.Element
import org.w3c.dom.NodeList

class PackageVisibilityTest {
    @Test
    fun installedPackagesAreNotReportedMissingOnAndroid11AndLater() {
        val screens = File("src/main/java/app/shaft/desk/Screens.kt").readText()
        val constants = Regex("""\bconst\s+val\s+(\w+)\s*(?::\s*String\s*)?=\s*"([^"]+)"""")
            .findAll(screens).associate { it.groupValues[1] to it.groupValues[2] }
        val checked = Regex("""\binstalled\s*\(\s*[^,]+,\s*(\w+)\s*,?\s*\)""")
            .findAll(screens).map { it.groupValues[1] }.toSet()
        assertTrue("No installed package checks found", checked.isNotEmpty())

        val declared = queriedNames("/manifest/queries/package")
        for (constant in checked) {
            val pkg = constants.getValue(constant)
            assertTrue("Android 11+ package visibility hides installed $pkg without a manifest query",
                pkg in declared)
        }
    }

    @Test
    fun localSpeechEnginesAreVisibleOnAndroid11AndLater() {
        assertTrue("Android 11+ package visibility hides speech engines without a manifest query",
            "android.intent.action.TTS_SERVICE" in queriedNames("/manifest/queries/intent/action"))
    }

    private fun queriedNames(path: String): Set<String> {
        val manifest = DocumentBuilderFactory.newInstance().apply { isNamespaceAware = true }
            .newDocumentBuilder().parse(File("src/main/AndroidManifest.xml"))
        val nodes = XPathFactory.newInstance().newXPath().evaluate(path, manifest, XPathConstants.NODESET) as NodeList
        return (0 until nodes.length).map {
            (nodes.item(it) as Element).getAttributeNS("http://schemas.android.com/apk/res/android", "name")
        }.toSet()
    }
}
