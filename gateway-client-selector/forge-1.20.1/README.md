# Forge client selector 1.20.1

Build with `python build.py --java-home <JDK 17>`. ForgeGradle 6.0.54 performs the
official 1.20.1 mapping and reobfuscation; the dependency is Forge 47.4.13 and the
mod accepts Forge 47 clients. The used login APIs also exist in the installed
The Fool Forge 47.3.12 runtime.

The client-only mod registers `mcws:select` using the public event channel. Its
`ServerCustomPayloadLoginEvent` handler marks the login query handled immediately,
copies at most 16 KiB, and schedules GUI state on the client thread. It replies to
the same login transaction only when the protocol requires it. It keeps the
previous connection screen ticking, and resumes it after ready. No lobby world,
website request, OAuth token, or credential exchange is used by this component.

`protocolTest` runs bounded headless protocol checks during `build`. All catalog
queries wait for selection; a wait is acknowledged only when the next wait arrives;
ready drains the held wait before its own reply. The proxy authenticates the player
and verifies backend readiness before sending ready.

The JAR and SHA-256 manifest are emitted under `build`. Compiling and checking this
component is not proof of a successful full modpack login; the build launches no
Minecraft GUI and never changes an existing client instance or world.
