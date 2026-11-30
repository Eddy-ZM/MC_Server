# World gateway selector component

The Java 21 Velocity plugin provides a clickable chat menu and `/worlds`, using
only the proxy's verified online-mode player UUID. It requires an authenticated,
certificate-pinned HTTPS controller on `127.0.0.1`; every target connection is
authorized before it is permitted. Missing configuration fails closed.

Build with `python gateway-selector/build.py --java-home <trusted-jdk-21>` from
the source checkout. The script downloads the pinned Velocity 3.5.1 build 615
API/runtime, compiles only these trusted sources, runs the Java/Python HMAC
test vector, and writes `panel/gateway-selector.jar` plus its checksum manifest.
The deployment must copy both files. Binary dependencies are not redistributed.

The exact plugin data path is `proxy/plugins/world-selector/config.json`.
The `world-selector` ID in `velocity-plugin.json` determines that data folder.
The controller key is distinct from the backend forwarding secret. No key,
filesystem location or private controller response is sent to game clients.

## Pinned configuration contracts

Backend settings were checked against the actual hash-pinned JAR bytecode and
the author documentation, rather than inferred from project names:

* NeoForged Velocity Support `1.0.0-1.21.1` / `1.0.0-26.1.2`:
  `net.swedz.velocitysupport.VelocitySupport.getSecretKey()` resolves
  `FMLPaths.GAMEDIR/forwarding.secret`, joins `Files.readAllLines`, and uses UTF-8.
  A trailing newline is therefore removed before the secret is used.
  [Author instructions](https://modrinth.com/mod/neoforged-velocity-support).
* Proxy Compatible Forge `1.3.1`:
  `org.adde0109.pcf.EarlyConfig` resolves `proxy-compatible-forge.toml` beneath
  the loader configuration directory and reads `forwarding.enabled`,
  `forwarding.mode`, `forwarding.secret`, `forwarding.approvedProxyHosts`.
  Generated settings use `[forwarding]`, `mode="MODERN"`, the exact shared
  forwarding key, and `approvedProxyHosts=["127.0.0.1"]`. Its built-in
  CrossStitch support is enabled. Forge 1.20.1 additionally gets the pinned
  Ambassador proxy plugin.
  [Author configuration](https://github.com/adde0109/Proxy-Compatible-Forge#configuration).
* FabricProxy-Lite `2.3.0`: `one.oktw.ModConfig` has `hackOnlineMode`,
  `hackEarlySend`, `hackMessageChain`, `secret`. The generated file is
  `config/FabricProxy-Lite.toml`; early sending is false and message-chain
  compatibility is true. The pinned CrossStitch `0.1.5` is also provided.
  [Tagged author config source](https://github.com/OKTW-Network/FabricProxy-Lite/blob/v2.3.0/src/main/java/one/oktw/ModConfig.java).
* BungeeForge `1.0.6` for Forge 1.7.10 / 1.12.2 uses legacy forwarding,
  `online-mode=false`, and no extra config file. Legacy forwarding does not
  validate a MAC secret: every generated backend must be loopback-only and
  accept game connections solely through the online-authenticating proxy.
  [Author usage](https://github.com/caunt/BungeeForge#usage).

The component factory does not declare a pack runtime-ready. Startup and real
authenticated client transfer must be checked separately. The original server
and mod files are never changed by component planning or provisioning.

## Local smoke verification

`smoke_proxy.py` starts only an owned temporary proxy on a free loopback port,
checks selector and Ambassador binary loading, and stops it. Its missing private
controller configuration intentionally leaves the selector disabled.

`smoke_controller.py` uses a newly generated temporary certificate and a private
HTTPS test controller, verifies actual Java HMAC headers and nonce uniqueness,
then requests graceful proxy shutdown via the signed heartbeat response. It
does not contact the production website, bind an original game port, start a
Minecraft backend, or read/write a user world.
