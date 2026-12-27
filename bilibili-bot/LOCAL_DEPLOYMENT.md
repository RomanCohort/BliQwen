# 本地部署说明（Windows）

本说明只覆盖本机准备与验证。这里的改动尚未部署到服务器；服务器阶段需在本地验收后另行规划。

## 访问地址与首次登录

默认面板地址为 `http://127.0.0.1:5000/`，只监听本机回环地址。端口和监听地址可显式配置：

```powershell
powershell -ExecutionPolicy Bypass -File .\start-local.ps1 -HostAddress 127.0.0.1 -Port 5000
```

也可通过环境变量 `PANEL_HOST`、`PANEL_PORT` 指定。不要在没有额外认证和网络隔离的情况下把地址改成 `0.0.0.0`。

首次启动会生成随机面板访问密码与会话密钥，保存在被 Git 忽略的本地文件：

```text
data\local_credentials.json
```

密码不会打印到终端或日志，也不会写进本说明。请用文件管理器或编辑器自行打开该文件读取 `CHAT_PASSWORD` 字段，登录后可在面板中修改。会话密钥为同一文件的 `SECRET_KEY` 字段；请用本机账户权限保护该文件，不要提交、上传或分享。

## 首次配置：面板、B站二维码、AI 模型

1. 启动面板后打开上述地址，输入 `data\local_credentials.json` 中的访问密码。
2. 进入「系统设置」。B站登录建议使用「扫码登录」；二维码与轮询仅在该功能被主动使用时才会访问 B站。也可以手动填写 Cookie，但不要将凭据粘贴到聊天或日志。
3. 在「系统设置」填写所选服务商的 `API Base URL`、`API Key` 和对话模型 ID。视觉、搜索、生图模型可分别配置；留空的独立项会回退到全局配置。保存后配置热更新，客户端只在真正发起请求时创建。
4. 未配置完整模型信息时，聊天、重新生成、快捷总结、AI 画图与「模型连接测试」会返回明确的「尚未配置」提示，不会发送占位凭据，也不会产生模型调用。
5. Embedding 是可选的。未配置时，普通面板功能和聊天记录不受影响；语义检索会回退到最近记忆，新记忆不会写入空向量。配置 `SILICON_API_KEY`、`EMBED_BASE_URL`、`EMBED_MODEL` 后才会创建 Embedding 客户端。

首次生成的 `config.json` 同样被 Git 忽略，所有 B站与 API 凭据字段保持空白。网络搜索、主动看视频/评论/点赞/投币/收藏/关注、自动发动态、性格演化/调度、私信自动回复、自动拉黑等开关默认关闭。这表示面板可用于首次配置，但不会自动操作 B站账号，也不会在后台自动触发付费模型调用。准备启用这些功能时，请在面板逐项核对账户、主人 UID、模型与行为范围后再开启。

## 面板生命周期

在仓库目录执行：

```powershell
powershell -ExecutionPolicy Bypass -File .\start-local.ps1
powershell -ExecutionPolicy Bypass -File .\status-local.ps1
powershell -ExecutionPolicy Bypass -File .\stop-local.ps1
```

启动脚本使用仓库内 `.venv\Scripts\python.exe`，后台隐藏窗口运行，工作目录固定为仓库目录，并启用 UTF-8。停止脚本只终止与 `data\run\panel.json` 中所有权标记、角色、工作目录、PID 和可执行文件名同时匹配的进程；陈旧 PID 或无关进程不会被按端口强杀。修改端口后重启即可，无需改动代码。日志位于：

```text
data\logs\panel.out.log
data\logs\panel.err.log
```

状态和 PID 记录位于 `data\run\panel.json`。重新启动前先运行 `status-local.ps1`；若异常退出，可运行 `stop-local.ps1` 清理记录，再启动。

## 可选 B站自动化进程

`ai.py` 是独立于面板的账号自动化进程，**默认绝不启动**。只有显式执行下面命令才会尝试启动：

```powershell
powershell -ExecutionPolicy Bypass -File .\start-local.ps1 -Bot
powershell -ExecutionPolicy Bypass -File .\status-local.ps1 -Bot
powershell -ExecutionPolicy Bypass -File .\stop-local.ps1 -Bot
```

启动前会检查 B站登录信息、API Base URL、API Key、对话模型 ID 是否齐全；缺任一项都会拒绝启动并列出原因。不要同时在本机和服务器运行同一账号的自动化进程。相关日志为 `data\logs\bot.out.log` 与 `data\logs\bot.err.log`，状态为 `data\run\bot.json`。

## 验证与维护

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests
.\.venv\Scripts\python.exe -m pip check
```

安装的精确版本记录在 `requirements.snapshot.txt`。首次安装时使用仓库内 `.venv\tmp` 作为临时目录、`venv\cache` 作为包缓存，以避开系统临时盘空间不足；这些目录均被忽略。仓库的 `data/`、`config.json`、`data\local_credentials.json`、`data\run\`、`.venv/` 与日志文件不应提交或随源码打包。

Web 面板只显式提供根页面模板和 `data\images\` 下的简单图片文件名；配置、源码、`.git`、数据 JSON 以及编码或穿越路径均不作为静态文件提供。未登录时，除根页面、健康检查、品牌信息、登录/登录状态接口和公开图片路由外，其余请求均要求会话认证。

## 下一阶段：服务器注意事项

服务器部署不属于本次本地改动。后续应重新生成服务器专用的随机密码和会话密钥，不复制本机凭据或 `data/`；使用独立系统账号、独立虚拟环境和受控服务；默认仍绑定回环地址并通过 SSH 端口转发访问；不要改动现有网站、nginx、系统 Python 或防火墙。只有在本地验收完成、模型和账号由用户自行配置、且确认不会与本机同时消费同一账号后，才考虑启用自动化进程。
