# Pre-world client selector

This client-only component handles the `mcws:select` login-query channel after the proxy authenticates the player. It does not create a client level, contact the website, access account tokens, or alter Mojang authentication. All other login queries retain the normal game/loader behavior.

Use the profile Java version from `artifact-manifest.json`, then run `./gradlew protocolTest build` (`gradlew.bat` on Windows). The wrapper distributions are checksum-pinned to official Gradle releases. `protocolTest` runs the headless state-machine vectors instead of a JUnit suite; `check` depends on that task.

The client holds all catalog-page responses until confirmation. It acknowledges the previous wait query only when the next arrives, preserving an outstanding login query; on ready it acknowledges the held wait and ready query. Page navigation and list scrolling remain local. Cancel disconnects without joining a fallback world.

`mapping-proof.txt` records the exact game method/field descriptors or Fabric remap data used by this profile. A successful build and protocol harness do not replace an actual authenticated client login/selection test; no game GUI was launched during construction.
