# Minecraft Server Panel

Windows 上通过 Tailscale 使用的 Minecraft 开服面板。玩家登录后可以启动服务器、查看只读日志、预约一分钟后保存关服，以及下载可导入 CurseForge 的客户端 ZIP。服务端文件仅留在主机，不提供服务端压缩包下载。

© 2026 Ziwen Mu. All rights reserved.

## 使用授权说明

**本项目未开放使用授权，公开仓库不代表开源授权。**

本仓库公开仅用于代码展示与阅读。除 [GitHub 服务条款允许的查看和平台内 Fork 等行为](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/licensing-a-repository) 外，未经版权所有者事先书面许可，不得使用、部署、修改、复制、再分发本项目代码，或将其用于商业用途。

本声明仅适用于本项目自有代码；第三方依赖及素材遵循各自的许可证。下文的安装、运行和测试说明仅供版权所有者及已获授权者参考。

## 已实现

- 后台独立“玩家导入”开关，默认允许。关闭后普通玩家的导入入口变灰，显示小字 `Service Unavailable`，后端在读取上传内容前拦截创建、上传和提交；管理员仍可导入，已有任务进度可只读查看。开关持久保存，登录、恢复会话和状态刷新都会更新导入权限。
- 管理员专用“后台管理”窗口及带维护公告的登录恢复入口，可开启或关闭网站维护。维护时普通页面和业务 API 返回 HTTP 503 与 `Retry-After: 300`，显示日常维护提示；现有普通会话也不能启动、下载或上传。管理员仍可登录关闭维护，维护页每 3 秒检查并在关闭后自动恢复正常登录界面，无需玩家手动刷新；游戏进程及已有存档保持运行。默认关闭，配置仅保存在主机。详见 [后台与维护模式](docs/administration.md)。
- 参考 Minecraft 官网的本地方块主题：深石顶栏、草地绿按钮、直角立体边框与浅石色面板，覆盖登录、服务器、各类弹窗和后台。中文与日志保持清晰，手机登录页一屏显示；不依赖外网字体或图片。
- 先选择用户、再输入密码的登录界面。管理员可以创建、删除网站用户，并切换“标准用户 / 管理员”权限；降级即时撤销管理能力，删除后原有登录会话立即失效。内置 Admin 不可降级或删除；其他管理员需先降为标准用户才可删除。
- 默认勾选“记住我（30 天）”，重开网页或重启面板后自动恢复登录。凭据仅通过 Secure/HttpOnly/SameSite Cookie 保存，主机私有 `remembered-sessions.json` 仅保存令牌摘要；不把密码写入浏览器存储。自动恢复重新检查账号、当前权限和 Tailscale 节点，退出登录撤销凭据。不勾选时使用浏览器会话 Cookie，不持久化到主机，服务端仍有 8 小时会话上限。
- 所有登录用户均可点击“修改密码”，输入当前密码并确认新密码。新建或修改密码限定 8–128 位英文字母、数字或英文符号（支持 `@`、`_`），禁止中文、空格及非 ASCII 字符，前后端同时校验；历史密码可验证后改为符合规则的新密码。修改后撤销该账号全部会话及记住登录凭据，要求重新登录；密码凭据版本会随哈希轮换，即使旧令牌尚未从磁盘清理也不能恢复。账号 ID、角色、Minecraft 名称和设备绑定不变。旧版未带凭据版本的记住登录需要重新登录一次。
- 所有账号成功登录均记录服务端核实的 Tailscale 设备，每个账号最多绑定两个不同节点，第三台拒绝登录。同节点换浏览器或清 Cookie 不增加名额。一个节点仍只绑定一个普通账号；Admin、EdwardMu 可在普通账号已绑定的节点登录，但同样记录设备并受两个设备上限限制。管理员可在用户管理中按账号查看首次及最近设备信息。复制会话到其他节点会被拒绝。
- 每次面板启动扫描 `D:\MinecraftServer`，识别手动加入的服务端；不会自动启动游戏服务器。
- 新导入或制作的服务器优先使用从 `25565` 开始的最小可用端口，补齐删除产生的空缺；同时避开游戏/RCON、活动任务和入口副本预留，不重排现有服务器端口。
- 每台服务器提供独立“存档入口”窗口，准备时显示实际下载/复制百分比与当前步骤。玩家点击 Minecraft“加入服务器”，通过正版验证后，在连接阶段选择世界；选定世界就绪后直接进入，无需先加载空大厅。六种客户端适配组件已构建，仍需逐包真实正版客户端验收。原服与存档保留；不同公开端口可同时运行，相同端口可保存多个已启用方案，但只能启动其中一个。原服或其他入口正在占用端口时禁止重复启动。失败显示一次性红色警告、具体原因和“请联系管理员。”；已知缺失依赖经可靠来源和文件校验后有限修复。操作、备份及现代/旧版转发边界见 [同端口世界入口](docs/world-gateway.md)。
- 已启用且适配成功的服务器提供“下载选档组件”小 JAR，已有客户端无需重新下载整个整合包。将其放入对应 CurseForge 实例的 `mods` 文件夹，再重启客户端；不要同时保留同一组件的旧版 JAR。完整客户端 ZIP 也会包含对应组件，服务端压缩包仍不提供公开下载。
- 每台服务器可打开“世界存档”窗口，按固定编号查看已有世界及实际参与玩家。所有登录用户可在完全停服后新建、切换；只改该服的所选世界，不自动开服。DC、OneLuckyBlock 等有地图模板的包默认用模板建立独立新存档；保留旧世界。操作说明及玩家识别边界见 [世界存档管理](docs/world-saves.md)。
- 存档支持在线修改显示名称，固定编号和真实世界目录不变。仅当前管理员可在完全停服后删除非当前存档：完整世界归档到 `D:\MinecraftServer_Backup\worlds` 后撤下列表，保留恢复信息，失败或中断时可回滚。当前存档需先切换到另一个世界再删除，普通用户不能调用删除接口。
- 同步网页启动和主机直接启动的服务器状态；日志不能输入命令。读取原始日志字节，兼容 UTF-8、GBK/GB18030、带 BOM 的 UTF-16，并处理实时半个中文字符。
- 启动前确认；运行后显示红色“关服”按钮。一分钟倒计时可取消；有人在线时阻止关服并显示“服务器安全策略中心”。
- 仅当前管理员可删除服务器，需二次确认且服务器完全停止；运行中、状态不明及关服倒计时均拒绝。整个项目目录移入 `D:\MinecraftServer_Backup`，同时保存原登记信息及校验过的客户端副本，再从网站和下载目录撤下。失败恢复原目录；未完成事务在网站下次启动、扫描目录前恢复。备份只保存在主机，不提供网页下载；结构及恢复说明见 [服务器删除与备份](docs/server-backups.md)。
- 操作结果、校验错误、加载失败和安全策略提示统一为顶部横幅，5 秒后消失；后台轮询不反复弹出同一错误，重新登录（含自动登录）不重放历史关服或导入结果。服务器运行状态、关服倒计时、导入进度和只读日志继续实时显示。
- 登录后每 3 秒刷新状态；日期为日/月/年。导入和首次加载提供加载状态及超时重试。
- 导入 ZIP、MRPACK、7Z、RAR、TAR、TAR.GZ、TGZ；支持有可靠版本信息的服务端包，以及 CurseForge、Modrinth、Prism/MultiMC、HMCL/PCL、原始客户端实例。
- 点击“导入整合包”打开独立弹窗，每次从空表单开始。创建任务后只展示本次任务的实时阶段、上传进度与只读日志，不读取历史任务列表。提交后关闭窗口不取消后台处理，重新打开或重新登录不恢复已提交任务进度；关闭后停止任务轮询并清空显示，终态也停止自动轮询。文件仍在上传/提交时防止误关窗口。
- 优先复用包内模组，合并 CurseForge 根目录与 overrides（后者优先）。有本地安装记录时按项目/文件 ID、文件大小及 SHA-1/MD5 核对，改名文件可按哈希匹配；只为剩余缺项请求 API。仅有 ID 清单但已打包 JAR、没有可用安装映射时，以包内内容继续隔离测试，并在日志明确无法逐项核对，不按模组数量宣称清单完整。生成的客户端不会再次列出已打包的模组下载项。
- 修复已知 Tombstone: Revived `4.0.0-2` 专用服务端启动崩溃：仅匹配准确原始 SHA-256 的 Minecraft 1.12.2 / Forge 文件，使用官方 `4.0.1-3` 并验证 SHA-256/SHA-1，服务端和新生成客户端保持一致；原上传不改动。明确的服务端启动致命异常立即结束隔离测试并显示首个模组及原因，不再因残留线程硬等十分钟。模组生成的 Forge 内置 `[Minecraft]` OP 条目仅按其准确 UUID/名称对兼容，不放宽真人白名单或创建者身份校验。
- 导入失败会在本次任务中生成诊断：客户端专用类、缺依赖、重复模组、Java 不兼容、内存/磁盘不足、配置损坏、端口占用及下载/隔离问题均有对应建议。已验证修复由可扩展规则库统一应用，客户端下载与服务端一致，修改后仍须通过实际隔离测试。未知问题停止并保留原包，不盲目删除模组或升级版本，也不循环重试、重复发布。扩展方法及边界见 [导入诊断与修复](docs/import-repair.md)。
- 分析 Minecraft 和加载器版本，准备原版、Forge、NeoForge、Fabric 服务端，隔离启动测试并验证保存退出，通过后才登记。
- 创建 `D:\MinecraftServer\项目名称_(端口)`；优先补齐最小可用端口并避开游戏/RCON 冲突；每个实际游戏后端的 RCON 端口为其游戏端口加 20。入口代理的公开端口与私有后端端口分别分配。正式入口启用正版验证和白名单，创建者从主机认证日志匹配 UUID，加入白名单并授予 OP 4 级。
- 生成 CurseForge `manifest.json` + `overrides/` 客户端 ZIP，保留客户端专用模组，过滤账号、日志、存档及主机信息。下载要求登录，支持断点续传。

“任何形式”受可靠元数据、完整依赖及模组兼容性约束。加密/分卷压缩包、缺少加载器版本、依赖不能下载、只适用于客户端的整合包，会明确失败，不会注册半成品。Quilt 可识别，但尚不自动制作服务端。RAR/7Z 需要安装可信的 7-Zip；需要补齐清单文件的 CurseForge 包才要求 API 密钥。客户端 ZIP 结构和校验已测试，尚未用 CurseForge 图形界面逐个导入、启动游戏。

## 目录

| 路径 | 内容 |
| --- | --- |
| `panel/` | Python 后端、静态前端、隔离执行器 |
| `scripts/` | 初始化、专用 Java/网络隔离配置、认证网络策略 |
| `tests/` | 后端测试和 Node 前端行为测试 |
| `gateway-selector/` | Java 21 世界选择器源码、构建及临时代理 smoke 工具 |
| `gateway-client-selector/` | 六种 Minecraft/加载器客户端选档组件源码与构建说明 |
| `panel/client-selectors/` | 经清单、JAR 标识及 SHA-256 校验的客户端组件 |
| `config.example.json` | 配置字段示例，不是可直接使用的生产配置 |
| `docs/curseforge-api.md` | 密钥申请和主机配置 |
| `docs/validation.md` | 验证范围和限制 |
| `docs/world-gateway.md` | 同端口入口、副本进度、适配与验证边界 |

仓库没有生产密码、API 密钥、TLS 私钥、玩家数据、第三方游戏模组或整合包；自有选档组件的构建产物按校验清单发布。

## 安装到另一台 Windows 主机

当前部署脚本以 `D:\MinecraftStartPanel`、`D:\MinecraftServer`、`D:\MinecraftImportWork` 和 `D:\MinecraftClientDownloads` 为默认布局。Python 3.12、PowerShell 7.2+、Node.js（测试用）、Tailscale、7-Zip 及需要的 Java 版本须先安装。Java 17 和 21 是导入执行器的最低准备要求，旧包还需要 Java 8。

1. 克隆仓库，在 PowerShell 7 中安装依赖并初始化。将示例 IP 换成主机自己的 Tailscale IPv4：

   ```powershell
   python -m pip install -r requirements.txt
   # 使用入口功能前构建可信选择器；JAVA_HOME 指向受信任的 JDK 21。
   python gateway-selector/build.py --java-home "$env:JAVA_HOME"
   .\scripts\initialize.ps1 -TailscaleAddress 100.100.100.100 -AdminMinecraftName YourGameName
   ```

   初始化交互设置 Admin 密码、创建私有 `users.json` 并生成证书，拒绝覆盖已有 `config.json`。安装副本中的示例 IP 会被替换。私有文件夹只允许当前用户、SYSTEM 和管理员访问。不要把初始化后的目录提交到 Git。其他账号由 Admin 在网页创建，仓库不附带默认密码。

2. 检查安装副本 `D:\MinecraftStartPanel\setup-import-worker.ps1` 中的 Java 路径，改为实际受信任的本机 Java 安装。管理员 PowerShell 中运行以下两条命令，依次配置专用执行器和正版认证网络策略：

   ```powershell
   & 'D:\MinecraftStartPanel\setup-import-worker.ps1' -EnableProductionFirewall
   & 'D:\MinecraftStartPanel\enable-import-auth-admin.ps1'
   ```

   脚本复制独立 Java、配置防火墙和受保护的 SYSTEM 网络代理任务。请先阅读脚本再在另一台主机执行；不要用脚本编辑器覆盖受保护的 Program Files 副本。脚本执行失败时修复报告的原因，不要手工把隔离验证标记改成成功。

3. 为面板所用 `python.exe`/`pythonw.exe` 设置 Windows 入站规则：TCP 8765、本地地址为该 Tailscale IPv4、远程地址为 `100.64.0.0/10`、接口为 Tailscale。给游戏服务器设置对应游戏端口的 Tailscale 入站规则。不要把 RCON 开给玩家。

4. 用安装依赖的同一 Python 先在前台启动以检查错误：

   ```powershell
   python D:\MinecraftStartPanel\panel.py
   ```

   浏览器访问 `https://主机TailscaleIPv4:8765/`。将生成的 `public-certificate.cer` 交给受信任的玩家并在其系统信任存储中安装；macOS 可使用“钥匙串访问”。**仅分发公有证书，不分发 `private-key.pem`。** 证书一年有效，更新后需重新分发。

5. 首次启动可扫描已有服务端；也可登录后上传新包。需要手动配置时，参照 `config.example.json` 的 `servers` 条目使用实际路径、Java 和端口。新建服务器前必须能在已有服务器的认证日志中找到创建者的正版 UUID；不采用玩家聊天里自报的 UUID 或离线 UUID。全新主机需先迁入可信服务器登录日志。后台运行可使用同一 Python 的 `pythonw.exe D:\MinecraftStartPanel\launcher.py`，并在 Windows 登录时启动它；仓库不会自动安装登录启动项。

路径自定义尚未覆盖全部管理员脚本；采用其他磁盘布局前必须同步修改脚本中的固定路径。现有服务端配置的变更需要其下次正常启动才生效。面板启动或更新不会重启游戏服务器。

本次部署策略使用主机私有配置 `gateway_default_enabled: true`：已有服务器及后续导入会尝试检查、准备和启用入口，等待原服完全停止，并保留原目录与存档。此开关不会自动启动游戏，也不绕过版本、组件或隔离要求。不同方案可共用一个公开端口登记，但实际运行仍互斥。新导入的 AppContainer 受限入口适配仍在完善，不能据此认定其真实客户端登录已通过；失败时保留明确状态。另一台主机启用前应先完成相应版本的组件构建和游戏验收。

## 使用与隔离边界

项目名称可留空自动生成；自填需包含“整合包名 + 版本号 + 所用 Forge/Fabric 版本号”。格式不完整时提示变红并阻止创建；Windows 文件夹不允许的字符替换为下划线。

上传文件不能作为主机用户执行 BAT、PowerShell 或任意安装器。新包先进行路径、链接、体积和元数据检查，随后通过 AppContainer 和 JobObject 运行受限 Java。测试阶段禁网并使用一次性测试世界，测试通过后正式配置启用 `online-mode=true`。正式隔离服只允许所需官方认证公网地址段的 HTTPS，阻止主机/LAN 出站；这也可能使依赖其他网络服务的模组不可用。原有手动安装的服务器保持其原有进程方式，不会因此自动变成隔离服。

服务端登记和客户端目录发布采用回滚流程。网页仅有固定的客户端 ZIP 与选档组件 ID 下载入口，两者都要求登录；没有服务端压缩包下载入口。仓库中的 `build_server_export` 是主机内部工具，不接入网页。

网站账号与 Minecraft 权限分别保存。删除网站账号会撤销网站登录；已有服务器内的白名单和 OP 需要由该服管理员管理。开启现有服务器白名单时保留其已有成员；新服创建者可在游戏内使用白名单命令添加朋友。

设备绑定保存在主机私有 `device-bindings.json`，包含首次/最近登录时间、账号 ID、Tailscale 节点 ID、设备名/系统/IP，以及浏览器可提供的平台、语言、时区、分辨率、色深、逻辑处理器数、近似内存和触控点数。管理员独占的 `/api/users/devices` 提供记录，普通用户或未登录者不能读取；权限降级后立即失去查看能力。浏览器字段仅用于记录，不能作为可信身份；不读取 MAC、硬件序列号、位置、Canvas 或 WebGL。所有账号需要从 Tailscale 或主机本地访问，本地连接映射到主机自身 Tailscale 节点；节点无法核实或绑定文件损坏时拒绝登录。v1 记录读取时无损转换，下一次成功写入升级为支持多账号审计的 v2。重新安装或重新注册 Tailscale 可能产生新节点，因此这不是不可绕过的物理硬件锁。删除再创建同名账号不会自动接管原账号设备绑定。

## 测试

在 Windows 和项目根目录执行。测试使用临时目录和进程替身，不会启动实际已有的服务器：

```powershell
$env:PYTHONPATH = (Join-Path $PWD 'panel')
python -m unittest discover -s tests -p 'test_*.py' -q
node tests/js/test-ui.cjs
node tests/js/test-import-ui.cjs
node tests/js/test-loading-ui.cjs
node tests/js/test-notifications.cjs
node tests/js/test-world-ui.cjs
node tests/js/test-world-actions-ui.cjs
node tests/js/test-gateway-ui.cjs
node tests/js/test-admin-ui.cjs
node tests/js/test-maintenance-ui.cjs
```

真实隔离开服、网络规则、TLS/Tailscale 和下载检查属于部署验证，不由仓库单元测试替代，详见 [验证记录](docs/validation.md)。
