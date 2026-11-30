# Connection-stage world selection

These client-only adapters implement the `mcws:select` v1 channel. The authenticated proxy sends a bounded world catalog before connecting a backend. The player chooses a world in a scrollable screen, waits for its server to become ready, and joins that world directly. Cancelling never enters a fallback world.

Current profiles: Forge 1.7.10, 1.12.2, 1.20.1; NeoForge 1.21.1, 26.1.2; Fabric 1.19.2. Each directory documents its exact loader build and trusted Java/Gradle requirements. Legacy adapters intercept only this component's custom payload before JoinGame; modern adapters handle login queries. They do not handle passwords or Microsoft tokens, change authentication, or send account data to another service.

Build the profiles with their documented commands, then collect verified artifacts:

```powershell
python gateway-client-selector/build_registry.py panel/client-selectors
```

The collector verifies the per-profile SHA-256 and embedded marker and rejects bundled Minecraft/loader stubs. Generated JARs and catalogs are deployment artifacts and stay outside Git. Gradle distributions and third-party build dependencies must come from the official sources declared by each profile.

Modern profiles can use `python gateway-client-selector/build_modern.py <profile> --java-home <JDK> --gradle <gradle.bat>` with a locally installed official Gradle distribution. Use the version pinned by that profile's `gradle-wrapper.properties` (Forge 1.20.1 uses Gradle 8.8). This source repository omits third-party binary wrapper JARs; the helper runs the installed Gradle directly and creates the build manifest used by the collector. Legacy Forge profiles use their own `build.py` scripts and Java 8 bytecode targets.

Installed clients need the matching JAR in their CurseForge instance's `mods` directory and a client restart. New CurseForge ZIP exports include the matching component automatically. Do not put the client component in a dedicated server's `mods` directory.

The builds, mappings, protocol state machine, packet codecs, and legacy bytecode hooks have automated checks. Those checks do not replace an actual premium Minecraft client login, screen interaction, and world join test for each modpack. Unsupported game/loader versions fail explicitly; there is no silent fallback to an empty lobby.
