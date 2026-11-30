# CurseForge API 密钥

官方入口：[About the CurseForge API and how to apply for a key](https://support.curseforge.com/support/solutions/articles/9000208346-about-the-curseforge-api-and-how-to-apply-for-a-key)。在页面的申请部分进入申请表，填写项目、联系方式和用途，按表单说明提交。审批由 CurseForge 完成；本项目不能代发密钥。

项目用途可据实际情况填写：

> A private Minecraft server management website for a small group of friends, accessible over Tailscale. Users upload modpack exports. The application resolves CurseForge project and file IDs to download the required files, prepares a compatible dedicated server, and generates a CurseForge-importable client pack. API keys remain on the host and are never sent to players or included in downloads. Files without an allowed download URL are not bypassed or scraped.

取得密钥后，在主机安装目录运行：

```powershell
& 'D:\MinecraftStartPanel\configure-curseforge-key.ps1'
```

脚本隐藏输入，将密钥保存在 `D:\MinecraftStartPanel\curseforge-api-key.txt`，设置当前用户、SYSTEM 和管理员访问权限。不要将它放进整合包、聊天记录或 GitHub。也可在启动面板的进程环境设置 `CURSEFORGE_API_KEY`；环境变量优先于私有文件。每次任务下载时读取，不需要把密钥发送给浏览器。

未配置密钥时，包含完整模组文件的包和不依赖 CurseForge ID 解析的格式仍可处理。只有清单、没有实际模组的 CurseForge 导出包会报告缺少密钥；下载被作者/API 禁止时也会停止，不会绕过限制。
