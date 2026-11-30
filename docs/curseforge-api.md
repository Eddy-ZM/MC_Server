# CurseForge API 密钥

官方入口：[About the CurseForge API and how to apply for a key](https://support.curseforge.com/support/solutions/articles/9000208346-about-the-curseforge-api-and-how-to-apply-for-a-key)。在页面的申请部分进入申请表，填写项目、联系方式和用途，按表单说明提交。审批由 CurseForge 完成；本项目不能代发密钥。

项目用途可据实际情况填写：

> A private Minecraft server management website for a small group of friends, accessible over Tailscale. Users upload modpack exports. The application resolves CurseForge project and file IDs to download the required files, prepares a compatible dedicated server, and generates a CurseForge-importable client pack. API keys remain on the host and are never sent to players or included in downloads. Files without an allowed download URL are not bypassed or scraped.

取得密钥后，在主机安装目录运行：

```powershell
& 'D:\MinecraftStartPanel\configure-curseforge-key.ps1'
```

脚本隐藏输入，将密钥保存在 `D:\MinecraftStartPanel\curseforge-api-key.txt`，设置当前用户、SYSTEM 和管理员访问权限。不要将它放进整合包、聊天记录或 GitHub。也可在启动面板的进程环境设置 `CURSEFORGE_API_KEY`；环境变量优先于私有文件。每次任务下载时读取，不需要把密钥发送给浏览器。

程序先检查包内实际模组。存在 `minecraftinstance.json` 安装记录时，按项目/文件 ID、大小及可用 SHA-1/MD5 核对 JAR，兼容 API 的 `algo` 与启动器的 `type` 哈希字段；文件改名后也可按哈希复用。全部满足时不读取 API 配置、不发送请求。部分缺失或校验不符时，仅补齐这些项；缺少密钥会说明未解决项数，不再误报整个包只含下载清单。

没有可用安装记录、清单只有项目/文件 ID，但已包含实际 JAR 时，优先以打包内容继续隔离开服测试；日志会说明无法把这些 ID 逐项对应到本地文件，测试通过不代表已证明原清单中每个独立模组都齐全。只有清单、空 mods 或无可用 JAR 的包仍需配置 API。客户端下载清单会去除已经打包的引用，避免启动器重复下载和覆盖。本地 Modrinth 清单文件也在哈希匹配后直接复用。

下载被作者/API 禁止时停止，不绕过限制。密钥只用于需要补齐的文件，不用于已有文件的本地识别。

文件 CDN 同样需要认证，参见 [CurseForge 官方下载认证说明](https://blog.curseforge.com/introducing-api-key-authentication-for-curseforge-file-downloads/)。程序向精确匹配的官方 API/CDN 主机发送 `x-api-key`；重定向到其他文件源时移除密钥，日志、客户端下载和浏览器响应不包含密钥。

有密钥不代表能自动补齐任意整合包。API 根据项目/文件编号解析下载；如果作者把模组放在其他网盘，且导出清单没有相应编号，密钥不能推断这份作者额外提供的文件列表。例如 [The Fool 官方说明](https://www.curseforge.com/minecraft/modpacks/the-fool) 要求另下载对应版本 mods 压缩包并放入 `overrides/mods`。这种包需先合并作者提供的模组，再上传；包内已经存在的 JAR 仍优先复用，不因为清单为空而要求 API。作者关闭第三方分发或 API 没有下载地址时，也仍需按作者允许的方式补充文件。
