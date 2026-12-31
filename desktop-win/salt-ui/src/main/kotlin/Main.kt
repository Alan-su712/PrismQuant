@file:OptIn(androidx.compose.ui.InternalComposeUiApi::class, com.moriafly.salt.ui.UnstableSaltUiApi::class, androidx.compose.ui.ExperimentalComposeUiApi::class, androidx.compose.ui.text.ExperimentalTextApi::class)
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.platform.FrameRecomposer
import androidx.compose.ui.scene.CanvasLayersComposeScene
import androidx.compose.ui.graphics.asComposeCanvas
import kotlinx.coroutines.Dispatchers
import org.jetbrains.skia.Surface
import androidx.compose.ui.text.platform.Font
import java.io.File

import androidx.compose.foundation.layout.*
import androidx.compose.runtime.Composable
import androidx.compose.ui.*
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.*
import androidx.compose.ui.graphics.painter.Painter
import androidx.compose.ui.graphics.vector.PathParser
import androidx.compose.ui.unit.*
import com.moriafly.salt.ui.*
import com.moriafly.salt.ui.sidebar.SideBar
import androidx.compose.foundation.background
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import java.io.DataOutputStream
import java.util.Base64
import org.jetbrains.skia.EncodedImageFormat

private val icons by lazy {
    val xml = object {}.javaClass.getResourceAsStream("/FluentIcons.axaml")!!.bufferedReader().use { it.readText() }
    Regex("""<StreamGeometry x:Key="(\w+)">([^<]+)</StreamGeometry>""").findAll(xml)
        .associate { it.groupValues[1] to it.groupValues[2] }
}

private class Glyph(private val key: String) : Painter() {
    val path by lazy { PathParser().parsePathString(icons.getValue(key)).toPath() }
    override val intrinsicSize = Size(24f, 24f)
    override fun DrawScope.onDraw() = scale(size.width / 24, size.height / 24, Offset.Zero) {
        drawPath(path, Color.White)
    }
}

private class Entry(fields: List<String>) {
    val x = fields[0].toInt()
    val y = fields[1].toInt()
    val width = fields[2].toInt()
    val height = fields[3].toInt()
    val icon = fields[4].takeIf { it.isNotEmpty() }?.let { key ->
        Glyph(if (fields[7] == "1" && key + "Filled" in icons) key + "Filled" else key)
    }
    val text = Base64.getDecoder().decode(fields[5]).decodeToString()
    val shortcut = fields[6].ifEmpty { null }
    val active = fields[7] == "1"
}

@Composable
private fun Workspace(kind: String, entries: List<Entry>) {
    val colors = SaltTheme.colors
    val scale = androidx.compose.ui.platform.LocalDensity.current
    val content = @Composable {
        Box(Modifier.fillMaxSize()) {
            entries.forEach { item ->
                with(scale) {
                    val box = Modifier.offset { IntOffset(item.x, item.y) }
                        .size(item.width.toDp(), item.height.toDp())
                    val tint = if (!item.active) colors.text else if (SaltTheme.configs.isDarkTheme) Color(0xFF8BC8FF) else Color(0xFF005DBB)
                    when {
                        kind == "tabs" || kind == "dock" -> Box(box, contentAlignment = Alignment.Center) {
                            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                                if (kind == "dock") item.icon?.let { Icon(painter = it, contentDescription = null, modifier = Modifier.size(16.dp), tint = tint) }
                                Text(item.text, color = tint, maxLines = 1, overflow = TextOverflow.Ellipsis,
                                    style = if (kind == "dock") SaltTheme.textStyles.sub else SaltTheme.textStyles.main,
                                    fontWeight = if (item.active) FontWeight.SemiBold else FontWeight.Normal)
                            }
                            if (kind == "dock" && item.active) Box(Modifier.align(Alignment.BottomCenter)
                                .fillMaxWidth().padding(horizontal = 8.dp).height(2.dp).background(colors.highlight))
                        }
                        item.icon == null -> Box(box, contentAlignment = Alignment.CenterStart) {
                            Text(item.text, modifier = Modifier.padding(start = 12.dp), color = colors.subText, style = SaltTheme.textStyles.sub)
                        }
                        item.width.toDp() < 100.dp -> Box(box, contentAlignment = Alignment.Center) {
                            Icon(painter = item.icon, contentDescription = item.text, modifier = Modifier.size(20.dp), tint = tint)
                        }
                        // 原生层固定选中底色，动效只移动图标和文字。
                        else -> RoundedColumn(
                            modifier = box,
                            paddingValues = PaddingValues(0.dp), color = Color.Unspecified
                        ) {
                            Item(onClick = {}, text = item.text, iconPainter = item.icon,
                                textColor = tint, iconColor = tint, tag = item.shortcut, arrowType = ItemArrowType.None)
                        }
                    }
                }
            }
        }
    }
    if (kind == "tabs" || kind == "dock") content() else SideBar(content = content)
}

// 标准输入仅接收导航标签与排版坐标，不加载账户、行情或插件。
fun main() {
    androidx.compose.ui.platform.registerSkikoComposeImplementation()
    val font = File("Assets/Fonts/MiSans-Regular.ttf").takeIf { it.isFile }?.let { FontFamily(Font(it)) }
    val output = DataOutputStream(System.out.buffered())
    val input = System.`in`.bufferedReader()
    var renderedPixels = 0L
    while (true) {
        val fields = (input.readLine() ?: break).split('|')
        val header = fields.first().split(',')
        val width = header[1].toInt()
        val height = header[2].toInt()
        require(width > 0 && height > 0 && width.toLong() * height <= 8_000_000)
        val entries = fields.drop(1).map { Entry(it.split(',')) }
        val content = @Composable {
            val family = when (header[4].substringAfter(':', "")) {
                "misans" -> font
                "yahei_ui" -> FontFamily("Microsoft YaHei UI")
                "yahei" -> FontFamily("Microsoft YaHei")
                "noto_sc" -> FontFamily("Noto Sans SC")
                else -> null
            }
            val styles = saltTextStyles()
            SaltTheme(configs = SaltConfigs.default(isDarkTheme = header[4].startsWith("1")),
                dynamicColors = SaltDynamicColors(
                    light = SaltColors.defaultLight(subText = Color(0xFF344155)),
                    dark = SaltColors.defaultDark()
                ),
                dimens = SaltDimens.default(padding = if (header[0] == "nav") 8.dp else 12.dp, subPadding = 4.dp),
                textStyles = saltTextStyles(main = styles.main.copy(fontFamily = family, fontSize = if (header[0] == "nav" || header[0] == "settings") 14.sp else 13.sp),
                    sub = styles.sub.copy(fontFamily = family))) {
                Workspace(header[0], entries)
            }
        }
        // 持有画布的所有权，在每次编码结束时立即释放底层像素。
        val png = FrameRecomposer(Dispatchers.Unconfined).use { clock ->
            val scene = CanvasLayersComposeScene(clock, Density(header[3].toFloat()), size = IntSize(width, height))
            try {
                scene.setContent(content = content)
                clock.performFrame(0)
                scene.measureAndLayout()
                Surface.makeRasterN32Premul(width, height).use { surface ->
                    surface.canvas.clear(org.jetbrains.skia.Color.TRANSPARENT)
                    scene.draw(surface.canvas.asComposeCanvas())
                    surface.makeImageSnapshot().use { frame ->
                        frame.encodeToData(EncodedImageFormat.PNG)!!.use { it.bytes }
                    }
                }
            } finally {
                scene.close()
            }
        }
        output.writeInt(png.size)
        output.write(png)
        output.flush()
        // 字形与绘制对象占用本机内存。按累计像素在回包之后清理，避免小堆长期保留本机资源。
        renderedPixels += width.toLong() * height
        if (renderedPixels >= 4_000_000) {
            renderedPixels = 0
            System.gc()
        }
    }
}
