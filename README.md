# Zven Imagegen

在 Codex 或 Claude Code 里使用独立的 OpenAI Images API 密钥和端点。支持指定模型、生成、参考图编辑、流式预览和 JSONL 批量任务。可以直连 OpenAI，也可以使用兼容的代理或自建网关。

## 安装

需要 Python 3.10+。只安装 [zven-imagegen](zven-imagegen/) 目录。用户级 Codex 安装可以使用下面的指令，安装的是远端分支里的版本。

```text
$skill-installer install https://github.com/zvensmoluya/zven-imagegen/tree/main/zven-imagegen
```

使用本地工作区版本时，在仓库根目录执行下面的 PowerShell 命令。只复制 Skill 本身，跳过托管虚拟环境和缓存。

```powershell
$target = "$HOME/.agents/skills/zven-imagegen"
New-Item -ItemType Directory -Force -Path "$target/scripts" | Out-Null
Copy-Item -LiteralPath ./zven-imagegen/SKILL.md -Destination $target
Copy-Item -Path ./zven-imagegen/scripts/*.py, ./zven-imagegen/scripts/*.ps1 -Destination "$target/scripts"
Copy-Item -Path ./zven-imagegen/agents, ./zven-imagegen/references -Destination $target -Recurse -Force
```

macOS / Linux 可以用以下命令安装。

```bash
target="$HOME/.agents/skills/zven-imagegen"
mkdir -p "$target/scripts"
cp ./zven-imagegen/SKILL.md "$target/"
cp ./zven-imagegen/scripts/*.py ./zven-imagegen/scripts/*.ps1 "$target/scripts/"
cp -R ./zven-imagegen/agents ./zven-imagegen/references "$target/"
```

Claude Code 用户将目标目录改成 `~/.claude/skills/zven-imagegen`。项目级安装可用 `.agents/skills/zven-imagegen` 或 `.claude/skills/zven-imagegen`。部分旧版 Codex 使用 `~/.codex/skills`。新会话中检查 Skill 是否已加载。

## 配置

在调用项目根目录创建一个私有配置文件。可以从 [.imagegen.env.example](.imagegen.env.example) 复制一份到 `.agentonlyenv`，使用官方接口时填入以下内容。

```dotenv
IMAGEGEN_OPENAI_BASE_URL=https://api.openai.com/v1
IMAGEGEN_OPENAI_API_KEY=your-image-api-key
# 可选，固定常用模型
# IMAGEGEN_MODEL=sunburst
# 仅在项目要求为 SVG 单独选择绘制模型时配置
# IMAGEGEN_SVG_MODEL=gpt-6.3-astra
```

- 同名进程环境变量优先。脚本从工作目录逐级向上查找，在每层依次检查 `.agentonlyenv`、`.imagegen.env`、`.env.imagegen`，只读取第一个找到的文件。
- 指定专用配置时，密钥和端点需配齐。两项均未配置时，入口才尝试成对读取 Codex 的 `auth.json` 和 `config.toml`。仅在子进程中设置对应的 `OPENAI_*` 变量。不要在对话、日志或版本库里分享密钥。
- 在其他项目使用时请自行忽略私有配置、生成文件和编辑状态。应用密钥的配额、权限及计费由所选服务决定。

## 选择模型

直接对 AI 说“用 zven-imagegen 快速出两张海报草稿”或“用 Sunburst 只改纸船颜色，构图不变”。[Skill 指令](zven-imagegen/SKILL.md) 让 AI 根据任务给出模型建议。脚本按明确的优先级决定实际模型，不分析提示词猜型号。

| 优先级（从高到低） | 设置 | 用途 |
| --- | --- | --- |
| 1 | JSONL 行内 `model` | 单独指定某一条任务 |
| 2 | `--model` | 本次手选，可用别名或服务商完整 ID |
| 3 | 进程环境 `IMAGEGEN_MODEL` | 当前环境偏好 |
| 4 | 私有配置 `IMAGEGEN_MODEL` | 项目默认偏好 |
| 5 | `--prefer-model` | 让 AI 按用途建议，不覆盖配置 |
| 6 | `sunburst` | 内置默认，完整 ID 为 `gpt-image-2.6-sunburst` |

`flare` 对应 `gpt-image-2.6-flare`，适合草稿和快速迭代。Sunburst 适合复杂排版、细节和局部编辑。自定义 ID 原样传递，适用于只提供特定型号的网关。选择失败时不会自动换模型。

以下是仓库内的 PowerShell 示例，已安装时把 `$ig` 替换为对应目录下的入口路径。

```powershell
$ig = "./zven-imagegen/scripts/invoke_imagegen.py"
python $ig models
python $ig models --remote
python $ig generate --prefer-model flare --prompt "一只蓝色纸船漂在水面上" --quality low --out output/imagegen/boat.png --dry-run
```

`models` 离线显示别名、默认模型和来源。`models --remote` 联网查询端点的模型列表，不生成图片。列表中出现某个型号并不能保证项目拥有该型号的全部功能。`--dry-run` 验证请求和输出计划，无需密钥或 SDK，不调用服务。移除该参数才实际生图。

## 生成和编辑

```powershell
python $ig generate --model flare --prompt "水彩画，蓝色折纸船漂在睡莲池中" --size 1024x1024 --quality medium --partial-images 1 --preview-dir tmp/imagegen/preview --downscale-max-dim 480 --out output/imagegen/boat.png
python $ig edit --model sunburst --image output/imagegen/boat.png --prompt "只把纸船和它的倒影改为朱红色" --constraints "保留构图、水彩笔触、纸船折痕及花朵位置" --complexity low --out output/imagegen/boat-red.png
```

- `--quality` 控制渲染质量，默认 `medium`。2.5 和 2.6 还支持 `xhigh`、`max`。2.6 的 `--complexity low|medium|high` 独立控制规划复杂度。简单改色可尝试 `low`，复杂关系和密集文字可尝试 `high`。
- `--prompt-file` 接受 UTF-8 文件。可补充 `--text`、`--style`、`--composition`、`--constraints` 等字段。`--no-augment` 只发送主提示词。详见[提示词示例](zven-imagegen/references/prompting.md)。
- 多次传入 `--image` 可以组合参考图，第一张作为编辑目标。`--markup` 接收与首图方向校正后尺寸一致的透明 PNG 标注层。`--mask` 指定蒙版。两者互斥。
- 输出默认在 `output/imagegen/output.png`。已有文件会在调用 API 前拦截，显式 `--force` 才允许替换。编辑始终另存。`--downscale-max-dim` 同时保存 `-web` 副本，原图保留。
- 透明背景使用 `--background transparent` 和 PNG 或 WebP。`--n` 生成同一提示词的不同版本。

### 多轮编辑

需要端点支持返回加密编辑状态。显式使用 `--save-state` 时，会在图片旁保存私有的 `.state.json` 文件。状态绑定原图字节和端点。继续编辑时使用同一组织、项目和地区，按原样保留图片和状态文件。状态缺失时需从图片开始新一轮。

```powershell
python $ig generate --model flare --prompt "一只蓝色折纸鹤" --background transparent --save-state --out output/imagegen/crane.png
python $ig edit --model flare --image output/imagegen/crane.png --continue-edit --save-state --prompt "只改成金色，保留角度和折痕" --background transparent --out output/imagegen/gold.png
```

状态模式单次只输出一张 PNG、JPEG 或 WebP，最多两张输入，不使用流式、标注或蒙版。查看[官方多轮编辑说明](https://developers.openai.com/api/docs/guides/image-generation#continue-an-edit-with-zero-data-retention)。

### SVG 和动画 GIF

```powershell
python $ig generate --prompt "A simple origami boat icon in three blue polygons" --output-format svg --model sunburst --svg-model gpt-6.3-astra --out output/imagegen/icon.svg
python $ig generate --prompt "A tiny paper boat bobbing on two ripples in a seamless loop" --output-format gif --model flare --frame-count 4 --frame-duration-ms 200 --out output/imagegen/loop.gif
```

两种格式均关闭流式和压缩参数，要求端点开放对应能力。SVG 只生成一张，编辑输入使用 PNG、JPEG 或 WebP。上例适用于启用了 SVG 绘制模型选择的项目，其他项目请省略 `--svg-model`。绘制模型会有单独的用量。GIF 支持 2–16 帧、每帧 20–2000 毫秒，建议从自动尺寸开始。详见[官方图像指南](https://developers.openai.com/api/docs/guides/image-generation#gpt-image-26)。

## 并发批处理与续跑

将每个不同的画面写成一条 JSONL 记录，保存为 UTF-8 的 `tmp/imagegen/jobs.jsonl`。

```jsonl
{"prompt":"蓝色折纸船，俯视","model":"flare","out":"output/imagegen/fleet/a.png"}
{"prompt":"红色折纸船，平视","model":"sunburst","out":"output/imagegen/fleet/b.png","complexity":"low"}
```

```powershell
python $ig generate-batch --input tmp/imagegen/jobs.jsonl --style "清透水彩，留白纸纹" --jobs 2 --resume --dry-run
```

- `--jobs` 或 `--concurrency` 可设 1–8，默认 1。先预检整批参数、重名和目标路径，再调接口。未指定 `out` 时，在 `--out-dir` 或默认输出目录按序号命名。批量预演按顺序输出 JSONL。
- `--resume` 只跳过所有预期文件均存在且通过格式检查的任务，已有残缺文件时停止。它不会对比旧提示词和模型，改参数时请另选路径。`--force` 与续跑互斥。
- `--fail-fast` 在任务失败后停止安排新任务，已经发出的请求仍会完成。其余情况下继续处理并以非零退出码报告失败。

## 流式兼容与依赖

静态位图默认流式，`--partial-images` 范围 0–3。指定 `--preview-dir` 后单独保存有效预览。接受 SSE、仅返回 partial 的正常结束流和直接返回 JSON 的兼容端点。流中断、缺图或返回损坏数据时，最多额外请求一次非流式结果，可能产生第二次费用。`--no-retry` 禁用回退，`--no-stream` 则从第一步起就不用流式。SDK 自身的请求重试已关闭。

入口只运行随 Skill 安装的脚本。真实请求自动创建 Skill 内的 `.venv`，检查 `openai>=2.40.0`。标注和缩略副本按需使用 `Pillow>=10.4.0`。只有需要指定引导解释器时才设置 `IMAGEGEN_PYTHON`。Windows 还可用 `invoke-imagegen.ps1`。更多选项见 [CLI 手册](zven-imagegen/references/cli.md)。

## 开发与验证

```powershell
python -m pytest -q
python -m compileall -q zven-imagegen/scripts
python ./zven-imagegen/scripts/invoke_imagegen.py generate --prompt "test" --dry-run
powershell -ExecutionPolicy Bypass -File ./zven-imagegen/scripts/invoke-imagegen.ps1 models
```

基础测试需要 pytest 8+。要覆盖真实 SDK 的流式和非流式解析，请在测试环境中同时安装 `openai>=2.40.0` 和 `Pillow>=10.4.0`。这两项测试会模拟网络传输，缺少依赖时跳过。如已安装 Codex Skill Creator，可用它的 `scripts/quick_validate.py` 检查 `zven-imagegen/` 元数据。真实生图会计费，开发测试默认离线。

## 许可证

[MIT License](LICENSE)
