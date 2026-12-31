plugins {
    kotlin("jvm") version "2.4.20"
    kotlin("plugin.compose") version "2.4.20"
}
repositories {
    mavenCentral()
    google()
}
dependencies {
    implementation("io.github.moriafly:salt-ui-desktop:3.1.0")
    implementation("org.jetbrains.compose.desktop:desktop-jvm-windows-x64:1.13.0")
}
tasks.processResources {
    from("../PrismQuantDesktop/Themes/FluentIcons.axaml")
}
// 两个组织发布的同名依赖不能互相覆盖。
tasks.register<Sync>("bundle") {
    into(layout.buildDirectory.dir("runtime"))
    from(tasks.jar)
    from(configurations.runtimeClasspath) {
        eachFile { name = file.parentFile.parentFile.parentFile.parentFile.name + "-" + name }
    }
}
