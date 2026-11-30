# Forge client selector 1.12.2

Client-only pre-world selection on the authenticated `mcws:select` connection.
It sends only bounded protocol replies and chosen world IDs, with no website or
Microsoft credentials and no external HTTP requests.

`build.py --forge-jar <trusted Forge universal JAR>` uses Java 8 bytecode and the
installed official client metadata/checksum. Compile-only SRG signature stubs are
audited against that exact Minecraft client and Forge's mapping file. They are
never packaged. The build verifies transformed real `NetworkManager` bytes using
ASM, including strict target selection and a second pass that makes no changes.

The client-only loading plugin adds one listener installation call at each return
of `NetworkManager.channelActive(ChannelHandlerContext)`. The handler runs before
FML and claims only the bounded selector payload. Other packets and normal Forge
negotiation remain in their original pipeline. The previous connection screen
continues ticking while the selection GUI is visible. Server-side misinstallation
does not register the transformer.

All catalog replies remain pending until selection. The current wait transaction
remains pending until its successor arrives; ready acknowledges the last wait and
then ready. No world is loaded by this component. A matching authenticated proxy
must select and verify the actual backend first.

Build and headless protocol/ASM checks do not replace testing an actual installed
Minecraft client and modpack login. No full Minecraft GUI is launched by this build.
