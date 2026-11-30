# World gateway selector component

The Java 21 Velocity plugin provides client-side world selection before the
first game world is loaded, plus `/worlds` for subsequent transfers, using only
the proxy's verified online-mode player UUID. It requires an authenticated,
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

## Selection before entering a world

Version 1.1 requires the matching loader/game-version client component in the
CurseForge download. The connection shows the saved-world chooser after premium
identity and catalog authorization, then starts only the selected backend and
routes directly to it after its current whitelist permission is rechecked. No
flat lobby, default-world selection or world reset is used. Missing components,
bad responses, cancellation and timeouts disconnect rather than load a fallback.
The private `prejoin_enabled` flag is optional and defaults to true; an explicit
false is retained only for the old operator-selected compatibility mode.

For Minecraft 1.13+, the hash-pinned proxy's native LOGIN query packets are
handled by an owned-ID adapter while the premium `LoginEvent` is awaiting the
selection. The public `LoginPhaseConnection` queue belongs to the earlier
pre-authentication phase and is deliberately not reused after premium login.
For 1.7.10/1.12.2, an isolated `mcws:select` PLAY-payload adapter runs after
premium login but before any JoinGame/backend packet. Other query IDs, Forge
handshake channels and packet buffers continue to the original proxy handler.
The adapter uses the actual player connection/channel and never accepts a
client-provided UUID, network target or filesystem path.

The raw UTF-8 JSON protocol uses `v:1`, `type`, and a per-connection 32-hex nonce.
All catalog pages (16 entries/page, at most 16 pages) are sent immediately. On
confirmation the client replies with the same `select` world ID to every held
catalog query. A new `wait` query is sent every 3 seconds; the client ACKs its
previous held wait only when the next arrives. On `ready`, it ACKs the final
wait then the ready query. The proxy does not complete LOGIN until every owned
query is answered. Each payload is limited to 16 KiB. Selection is limited to
120 seconds and backend warmup to 180 seconds; connection teardown cancels all
selection state. Pending premium players are included as `pending-selection`
in signed heartbeats so they remain visible to safe-shutdown checks.

## Localhost game access

When the proxy binds a specific Tailscale address, the selector also listens
on `127.0.0.1` and `::1` at the same game port. Both local listeners forward
opaque TCP bytes to the proxy's existing bound address, so localhost clients
still pass through online authentication and the same world authorization.
No LAN wildcard listener or separate offline backend is exposed. If the proxy
already binds a loopback or wildcard address, the additional relay is skipped
to avoid a forwarding loop. An occupied/unavailable local address produces a
warning without stopping the existing proxy endpoint.

The relay belongs to the proxy process. Proxy shutdown closes its listeners
and live connections, independently of website availability. It limits active
connections to 64, uses fixed 32 KiB buffers, and preserves TCP half-close.
The build runs temporary IPv4/IPv6 echo-socket checks for byte preservation,
capacity, bind conflicts, shutdown cleanup and immediate port reuse; these do
not start Minecraft, bind a production port or access user worlds.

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
