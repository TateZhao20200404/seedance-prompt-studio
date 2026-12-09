# Seedance Prompt Studio

面向跨境电商短视频内容的本地工作台：将商品资料、参考素材和母提示词组织为可编辑的视频提示词，并连接视频生成服务完成报价、提交、查询与成片下载。

界面和 API 在本机运行，支持 Windows 与 macOS。除了浏览器操作，也提供机器调用 API 和 MCP Server，便于接入 Agent 工作流。

## 核心功能

- **商品与素材管理**：集中填写商品事实、卖点、场景和内容限制；支持参考图片与视频。
- **AI 提示词裂变**：通过 DeepSeek，从一条母提示词生成多条差异化提示词，保留商品事实和硬性限制。
- **提示词资产管理**：编辑、复制、多选、删除，以及 TXT / CSV 导出和项目 JSON 备份。
- **多服务商视频生成**：支持 KOKO 与 NonLinear，可按模型选择时长、比例、分辨率、音频和参考素材。
- **费用与任务管理**：提交前报价，跟踪任务状态并下载成片；支持幂等键，降低重试导致重复提交的风险。
- **英法双语内容流程**：提示词、任务筛选及下载文件名均支持 EN / FR 标记，面向英国和法国市场分别管理。
- **Agent 集成**：提供 `/api/v1/*`、OpenAPI 规范、工具定义和 MCP stdio Server。

## 技术特点

- Python 3.9+，仅使用标准库，无需安装第三方 Python 依赖。
- 单页 HTML 界面，无前端构建步骤。
- 模型参数与提示词长度校验，减少无效请求。
- NonLinear 按报价冻结 credits，失败按接口机制退款；重试可复用幂等键。
- 浏览器会话与机器 API Token 分离，支持本机或可信局域网访问。

## 快速启动

项目程序位于 [`seedance_prompt_studio/`](seedance_prompt_studio/) 目录。

### Windows

1. 安装 Python 3.9 或更高版本。
2. 双击 `seedance_prompt_studio/start_windows.bat`。
3. 打开 `http://127.0.0.1:8765`，使用启动窗口显示的访问密码登录。

### macOS

1. 安装 Python 3.9 或更高版本。
2. 双击 `seedance_prompt_studio/start_mac.command`；如被系统拦截，右键选择“打开”。
3. 打开 `http://127.0.0.1:8765`，使用启动窗口显示的访问密码登录。

也可以在程序目录直接运行：

```bash
python3 app.py
```

提示词生成需要自行配置 DeepSeek API Key；视频生成需要配置 KOKO 或 NonLinear 的有效密钥与额度。未配置密钥时仍可查看本地界面，但无法完成对应的在线生成。

## MCP / Agent 调用

先启动 Studio，再将 `seedance_prompt_studio/mcp_server.py` 挂载到支持 MCP stdio 的客户端。它提供五个工具：

| 工具 | 用途 |
| --- | --- |
| `list_video_models` | 查询模型、参数限制和价格 |
| `quote_video` | 提交前查询费用与余额 |
| `submit_video` | 创建视频生成任务 |
| `get_video_task` | 查询进度、结果或失败原因 |
| `download_video` | 将成片保存到 Studio 下载目录 |

典型流程：

```text
list_video_models → quote_video → submit_video → get_video_task → download_video
```

Token 默认读取程序目录的 `api_token.txt`，也可通过 `SPS_API_TOKEN` 配置。完整配置示例、REST API 参数和 OpenAPI 入口见 [`seedance_prompt_studio/README.txt`](seedance_prompt_studio/README.txt)。

## 安全与使用说明

- 服务使用 HTTP，请仅在本机或可信局域网中使用，不要直接暴露到公网。
- 不要把真实 API Key、Token、访问密码、`server_config.json` 或本地下载内容提交到 Git。
- 商品资料、提示词与参考素材会发送给所配置的第三方服务，使用前请确认授权及数据处理条款。
- 真人、品牌及其他第三方素材须具备相应使用权；生成结果仍需人工审核后发布。

## 文档

完整功能说明、服务商配置、故障排查与本地数据说明：

**[查看 README.txt](seedance_prompt_studio/README.txt)**
