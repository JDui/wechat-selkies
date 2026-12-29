# WeChat Selkies AXiVer

在 NAS 或服务器上用 Docker 运行 Linux 版微信和 QQ，通过 Selkies WebRTC 在浏览器里收发消息、传文件。支持聚合会话、完整桌面和双窗口分屏。

[快速开始](#快速开始) · [使用聚合模式](#使用聚合模式) · [近期更新](#近期更新)

## 微信与 QQ 聚合模式

**在同一列会话中切换微信和 QQ。** 左侧按最新消息排列会话，头像角标标明来源。搜索联系人、群名或消息摘要，点选会话后，右侧就会显示对应客户端的原生聊天区。

![从微信「设计协作」切换到 QQ「星图工作室」，再返回微信](docs/images/aggregate-315-switch.gif)

**收起侧栏，给聊天留出更多空间。** 点击搜索框左侧的双气泡，侧栏就会从 300 px 缩至 68 px。未读数、置顶标记和平台图标仍然可见，点击头像就能换会话。

![侧栏收起后，左侧保留会话头像和未读提醒，右侧显示完整的 QQ 群聊与引用消息](docs/images/aggregate-315-folded.png)

> 两幅预览均使用 3.1.5 版聚合栏和模拟聊天画面。头像、昵称、群名、图片及消息均为虚构内容。当前源码为 `3.1.12`。[下载 3.1.5](https://github.com/JDui/wechat-selkies/releases/tag/v3.1.5) · [从源码构建](#构建-amd-镜像)

## 主要功能

- **微信与 QQ 聚合模式**。统一搜索两端可读取的会话，跳到下一条未读，或把文件拖到目标会话转发。群助手、公众号等入口直接打开原生页面。
- 浏览器访问微信 / QQ，无需在本机安装客户端。
- 数据持久化到 `/config`，便于迁移和升级。
- 支持中文字体、本地输入、图片剪贴板、文件传输。
- 支持 AMD64 / ARM64 构建。
- 可选 `/dev/dri` 硬件编码，失败时自动回退 CPU。
- 自动启动微信，可选自动启动 QQ。
- 进程看门狗、X11 健康检查、QQ 卡死检测和自动拉起。

## AXiVer 新增功能

- **PIN 接管会话**：设置 `PASSWORD` 后，只有主动输入 PIN 的浏览器会成为唯一活动会话。刷新、睡眠唤醒、WebSocket 自动重连不会抢占当前会话。
- **旧会话强制回 PIN**：新的 PIN 登录成功后，旧 WebSocket 会被关闭并返回 PIN 页面，旧 Cookie 和旧 localStorage 不能绕过登录。
- **左侧侧边栏修复**：恢复 Selkies 原生左侧抽屉按钮，避免误把全屏按钮、分屏按钮或底部 Dock 按钮识别成侧边栏按钮。
- **快捷键**：`Alt + M` 打开 / 关闭左侧侧边栏。
- **视频软恢复优先**：遇到卡流、疑似画面乱块、解码异常时，先重建视频流和编码 pipeline；连续失败后才执行 X11 重修复。
- **底部快捷 Bar**：提供剪贴板、微信、QQ、分屏等常用入口，并支持折叠；收纳后只有三角按钮占用点击区域，其余位置可继续操作远程页面。
- **分屏工具**：支持左右分屏、上下分屏、全部全屏等布局。
- **自动分屏**：可在“妙妙小工具”中持久开启；每次从 PIN 进入或点击浮动 Bar 的分屏按钮时，宽高比超过 `4:3` 会直接左右分屏，低于 `3:4` 会直接上下分屏，阈值范围内（含边界）直接全部全屏；关闭此选项时，浮动 Bar 的分屏按钮仍会弹出布局菜单。
- **图片粘贴增强**：浏览器 `Ctrl + V` 可将图片写入远端剪贴板，并可自动粘贴到聊天输入框。
- **按需剪贴板同步**：不再监听本机剪贴板；`Ctrl+C` / `Ctrl+X` 会先让远端应用复制/剪切，再收取远端剪贴板，`Ctrl+V` 会先把本机剪贴板写入远端再粘贴。远端剪贴板若由应用自身发生变化，也会自动收剪板，并在底部活动提示中显示进度、成功、无变化或失败状态。
- **链接本地打开**。浏览器显示确认卡片。普通链接可从历史再次打开。QQ 邮箱及部分 QQ 登录域名的链接仅供当次确认，不加入前端历史。
- **通知穿透**：微信 / QQ 的提醒可同步到浏览器 Notification、页面标题和底部按钮状态。
- **通知中心**：右侧可收纳通知中心集中显示微信、QQ、剪板、系统、工具和链接事件；推流流量总计保留在通知中心顶部摘要，实时网速与往返延迟移至快捷 Bar 左端，不再刷屏进入历史列表，同类系统级通知会在 1 分钟内合并为最新一条。
- **局域网发现广播**：可在侧边栏【妙妙小工具】中启用 mDNS 广播并设置广播名，供单窗口客户端优先发现局域网地址。
- **输入采样增幅**：可在侧边栏【妙妙小工具】中把指针与触摸输入的上报采样频率设为基准的 `0.5×～2×`（基准为触控板 60Hz、鼠标 125Hz），默认 `1×`；设置持久保存到 `/config/state`。
- **动态节流**：浏览器长时间无鼠标键盘交互后，可在低带宽、低帧率或低占用模式之间切换，降低客户端解码、渲染和 NAS 出站带宽压力；全帧 H.264 / H.265 / AV1 支持原生帧率和质量参数热更新，不因调节而重建采集。
- **静息优化与深度休眠**：普通静息保持微信 / QQ 收消息并减少后台开销。设置 `PASSWORD` 且启用 `SELKIES_CONTAINER_SLEEP=true` 后，达到待机时间会暂停桌面、应用、推流等工作进程，只保留登录页、鉴权、唤醒及必要监督服务；输入 PIN 后恢复。深度休眠期间不实时收消息。

## 使用聚合模式

首次使用默认进入桌面。打开侧边栏，在「妙妙小工具」标题下点 **桌面｜聚合** 即可切换，收起设置组后开关仍然可见。也可以点桌面浮动栏的「聚合」。要切回桌面，在聚合栏点齿轮，再在「妙妙小工具」中选「桌面」。系统记住最后一次成功的选择。

点击搜索框左侧的双气泡收起侧栏，再点状态圆点下方的双气泡展开。左上角圆形占位留给本地客户端。窄屏使用侧边抽屉。

- **自动同步**。进入后自动读取两端会话列表的名称、摘要、显示时间和未读标记，按最新消息优先排列。新消息会把对应行移到前面，当前聊天保持选中。时间只显示到日期的行无法精确到分钟。时间未知的排在后面。
- **自动翻页补读**。只读到一屏时，先尝试在完全遮住的后台窗口里翻页。前台列表须被聚合栏遮住，且连续 3 秒没有操作。核对原页恢复成功后，才把新会话一起加入左栏。点屏外会话时会重新定位，按 Esc、切回聊天区输入或改点其他会话可取消。关闭主动翻页可设置 `SELKIES_AGGREGATE_BACKFILL=false` 并重建容器，原有列表读取和原生入口仍可用。详见[补读与上传通知验证](docs/features/aggregate-backfill.md)。
- **打开聊天**。点击行或者搜索名称、应用或消息摘要后按回车。用上下键选择、Esc 清空搜索。左下角双箭头优先跳到未静音的未读会话。头像区域无法可靠辨认时用名称首字，右下角标识所属平台。
- **原生页面**。点击 QQ 群助手、微信公众号、订阅号或折叠的群聊等入口，校验入口并发送点击后直接显示客户端原生页面。点左侧“返回聚合”恢复之前的搜索和滚动位置。独立弹窗仍由客户端管理。原生页面显示期间暂停聚合列表扫描，返回后重新同步。需要旧版组内列表时可以设置 `SELKIES_AGGREGATE_NESTED_GROUPS=true` 并重建容器。
- **右键操作**。在会话上右击或按 Shift+F10，可打开会话、复制名称或摘要、进入原生列表、跳到下一条未读或刷新。搜索框支持复制、粘贴、全选和清空。聊天区的右键交给原生客户端。
- **阅读提醒**。已确认打开的会话会清除本次聚合未读，只有客户端仍显示的旧计数会被暂时忽略。摘要、时间或计数出现新变化时重新判断。其他会话和切换途中新到的通知仍可提醒。普通未读显示红色。客户端明确标记为免打扰的会话保留灰色计数，双箭头跳过它们。仅有免打扰未读时，来源和展开按钮显示灰点。通知可与免打扰会话唯一对应时，仅记录在通知中心，不触发网页标题提醒和浏览器通知。
- **主窗标题栏**。识别到聊天列表后，微信和 QQ 主窗默认分别上移 34 和 32 个远程桌面像素，底部按窗口允许的高度补齐。可在 Compose 环境变量中调整 `SELKIES_AGGREGATE_WECHAT_TITLEBAR` 和 `SELKIES_AGGREGATE_QQ_TITLEBAR`，范围 0–96，设为 0 可关闭。原生列表、登录窗和图片、视频查看器保留标题栏。
- 搜索框下方的 **微信、QQ** 分别标出当前可读条数。“12 项”表示目前能读取 12 项，仍可能有其他会话。“12/150”表示列表声明 150 项，当前只读到 12 项。搜索只覆盖当前索引。
- **找不到会话时，直接点上方的微信或 QQ。** 聚合栏暂时收起，原生窗口铺满画面。可在客户端中搜索、滚动、打开聊天。点左边缘的“返回聚合”即可恢复刚才的搜索、位置和侧栏宽度。收起侧栏时也可点击平台图标。应用未启动时点击会先启动它。
- 应用有未读提醒但没有可定位的未读行时，双箭头会打开对应的原生列表。若会话位置已被复用，或同名联系人无法区分，程序会拒绝不确定的跳转。处理登录、文件选择和通话弹窗后可点刷新重试。
- **使用原工具栏**。剪贴板双向传输、网速和往返延迟沿用原有显示偏好。剪贴板按钮可在「妙妙小工具 → 界面与操作 → 工具栏剪贴板按钮」开启。两枚剪贴板按钮与 QQ 邮箱、下一条未读、刷新共用一行。返回桌面后保留原浮动栏的位置和显示设置。
- **跨会话拖放**。从远端微信、QQ 或文件管理器拖到左栏，看到目标会话高亮后松开，内容会按原生拖放交给该会话的输入框。按住不放，在同一行停留 1.2 秒会尝试切换对话，之后可以继续拖到右侧再松开。展开和收起侧栏时均以进度条提示悬停进度。移到另一行会重新计时。整个过程不会模拟回车。是否接受、是否显示发送确认取决于客户端。无法确认当前选中行、同名冲突、弹窗遮挡、登录状态变化时会中止。拖动期间列表暂缓重排。
- **下载到本机**。从容器拖一个已下载的文件到左栏底部按钮行，显示“拖入以下载到本机”后松开。网速、状态条、会话区和展开按钮均不触发下载。桌面模式沿用原来的浮动工具栏。
- **适用范围**。会话行只用于选中目标。松手时远端保持原来的拖拽，确认目标后把指针移入输入框，再释放一次左键。内容和格式由拖动源与原生输入框直接协商。底栏下载仍检查文件来源目录。电脑本地文件拖进浏览器仍走原来的上传流程。
- **打开 QQ 邮箱**。左下角信封在新标签页打开 [QQ 邮箱网页版](https://mail.qq.com/)，沿用本机浏览器登录状态。需要 QQ 原生跳转时点搜索框下的 QQ，使用客户端自己的邮箱按钮。若它调用系统浏览器，启用「链接本地打开」后可在确认框继续跳转。是否免登录取决于客户端和邮箱服务。
- 聚合模式没有分屏。桌面的分屏菜单、自动分屏、QQ 空闲失焦和可选的悬浮分屏工具在聚合期间暂停。返回桌面时恢复仍存在的主窗口布局，桌面的自动分屏偏好不变。附属弹窗的位置和固定尺寸登录窗的最大化标志可能变化。
- 同一容器桌面的浏览器共享模式。刷新页面会重新同步，保留 `/config` 重启时会沿用上次选择。`/config/state/aggregate-mode.json` 只记 `desktop` 或 `aggregate`，缺失或损坏时默认桌面。写入失败时本次切换仍生效，界面会提示未保存。窗口位置和会话索引只留在内存中。如需保留原先的窗口布局，请在重启服务前切回桌面。

镜像默认启用 Linux AT-SPI 无障碍支持。设 `SELKIES_AGGREGATE_ACCESSIBILITY=false` 后重建容器可关闭新增支持，自动会话同步也将不可用。只在聚合期间扫描会话列表，索引保存在内存中，返回桌面即清空。连接同一桌面的浏览器会共享该列表。未验证真实登录后的覆盖范围。详见[会话覆盖与原生列表兜底](docs/features/aggregate-coverage.md)和[首版性能与兼容性记录](docs/features/aggregate-mode-validation.md)。

## 近期更新

### 3.1.12（未发布）

- 微信内部跨会话拖动时，在原生拖出端结束自己的拖动循环后保留此次传输。鼠标仍按住时可以切换会话，实际松手并再次确认目标后才允许输入框向原应用取内容。按 Esc 可取消。不会读取聊天记录、保存拖动正文或改写系统剪贴板。
- 在切换过程中移向右侧时，为微信公布选中状态留出短暂缓冲。若目标改变，放弃投放。普通点击被本应用残留的拖放区域挡住时，等区域退出后重新核对落点。失败日志只记录阶段和耗时。

### 3.1.11（未发布）

- 直接松在会话卡片上时，立刻走悬停切换的选中流程，保持原始拖拽进入目标输入框，在框内移动后只松手一次。手动悬停仍为 1.2 秒，切换完可以继续拖。
- 微信未选中会话时，优先使用原生行的打开动作。外部应用拖入时，若微信已接收悬停事件却迟迟不切换，校验窗口、拖出进程和原生行后尝试定向选中。只有确认目标会话后才允许投放。
- 仅在按住时无法选择会话且支持复制时，才尝试松手后转交。已经进入原生投放流程的内容不会再次转交。日志中的 `mode=native stage=finished accepted=1` 表示观察到了原生应用的成功回执。未观察到回执时不会重投。

### 3.1.10（未发布）

- 悬停切换缩短到 1.2 秒。微信按原生会话行的位置处理拖入和后续移动，离开目标行即取消。QQ 沿用原来的悬停选择动作。
- 在聚合栏松手时，对支持复制的拖拽，先让原生窗口打开目标会话，再由输入框直接向原应用取内容。聚合栏不读取拖拽正文、不改写剪贴板，也不会按回车。
- 输入框接受拖放后再次核对窗口和会话。同一次拖放最多提交一次。日志中的 `mode=handoff` 和 `stage=finished` 表示原生客户端已返回完成回执，是否发送仍由用户和原生客户端决定。

### 3.1.9（未发布）

- 悬停切换缩短到 1.5 秒，展开和收起时都只显示进度条，保留消息预览和头像。
- QQ 逐项核对原生会话行的点击动作。微信没有提供列表选择接口时，尝试向原生会话行传递悬停事件。只有确认选中目标会话后才将原始拖拽移到输入框释放。
- 微信和 QQ 分别补取被遮挡的头像。列表刷新时，只有会话及相邻行能够对应才沿用之前的头像。
- 排查拖放时，可在 `/config/logs/session-auth-bridge.log` 和 `/config/logs/notification-bridge.log` 中按 `[aggregate-drag]` 和同一 `visit` 编号查找悬停、切换、输入框定位及松手记录。`released-in-editor` 表示已在输入框位置释放鼠标，客户端是否接收仍以原生界面为准。`[aggregate-avatar]` 记录可见行数、缺图数和重试状态。

### 3.1.8（未发布）

- 直接拖放保留原始拖动源。悬停 2 秒只通过辅助功能选择会话，无法确认时取消，不再向会话卡片补发鼠标按键。
- 快速切换时保留最后一次选择，忽略中间会话的迟到响应。切换失败时服务端只记录原因，不记录会话名称或内容。

### 3.1.7（未发布）

- 跨会话拖放时显示 2 秒倒计时，收起侧栏后可在头像上查看剩余时间。切换失败时仍可在目标行松开，单独尝试投放。
- 直接投放时让原生拖放坐标和输入框位置保持一致，并区分未确认会话、客户端拒绝和未回执等情况。

### 3.1.6（未发布）

- QQ 窗口被遮挡或头像移出屏幕时，支持通过 XComposite 读取已核对的头像区域。列表整体移位时，结合会话摘要、时间与相邻行核对旧头像。
- 拖到会话上松开会优先定位原生输入框。按住停留 3 秒可在支持无障碍选中的客户端中切换会话并继续拖动。

### 3.1.5

本次发布包含下方 3.1.0 至 3.1.4 的开发阶段改动。镜像精简了重复的系统层和开发工具，微信、QQ、字体和音视频组件仍随镜像提供。

- 收起侧栏后为聊天区多留出 20 px，头像和工具按钮与客户端状态点对齐。双气泡图标中的箭头表示展开或收起。
- QQ 翻页补读也采集已核对的头像。沿用时间和容量上限，避免未绘制或被遮挡的图标覆盖已有头像。

### 3.1.4（未发布）

- 点击时立即从聊天区边缘看到涟漪，圆心仍在点击处。扩散用时 390 毫秒，网格在 18 毫秒内盖住原画面。原生请求较慢时只延长网格遮挡，取消结束时的过曝。
- QQ 群助手、微信公众号等入口只校验并点击原生父项一次。不再等子列表或标题出现，也不把子列表作为会话列表同步。入口已变化时仅显示原生窗口，提示手动选择。

### 3.1.3（未发布）

- 聚合栏左上为本地客户端状态球留空，点击 SNSBOX 图标可收起侧栏。搜索和设置与聊天标题对齐，平台入口和会话列表同步上移。
- 切换会话前，右侧网格用 24 毫秒淡入，等遮罩绘制后再发送切换请求。确认切换后，灰阶涟漪加速向外扩散，环内干涉色带轻微起伏，扫过的网点在原地消退，网格逐渐加速淡出。聊天区在过渡结束时轻微提亮再恢复。遮罩淡入期间连续选择会话时，只发送最后一次选择。

### 3.1.2（未发布）

- 切换会话时，仅右侧聊天区淡入与桌面一致的网格底色。一道带彩边的宽幅灰阶涟漪从点击位置向外扩散，波峰持续起伏，随后与网格一起淡出。聚合栏始终位于过渡层上方。

### 3.1.1（未发布）

- 切换会话时，带轻微扰动的灰阶牛顿环从点击位置扩散，环边呈现细彩虹纹。键盘打开会话时从目标行中心扩散。遵循系统减少动态效果偏好。
- 聚合栏四角圆角，栏间距缩至 4 px。群助手和公众号默认进入原生页面。列表重复重绘时降低读取频率。

### 3.1.0（开发版，未发布）

- 聚合栏只挂载可见会话和相邻缓冲行。搜索、键盘导航、下一个未读仍覆盖整个索引。滚动时按会话标识保留位置，拖放期间冻结接收目标。
- 快速连续切换优先响应本页最后一次选择。微信文章返回时批量读取列表标签，点击前再次核对目标和邻行。聊天切换确认后，焦点交回 Selkies 的输入法。客户端暴露唯一可验证的编辑器时会同时请求原生焦点，不模拟点击输入区或发送键。
- 新网页和服务端协商增量同步。版本不匹配、断线或记录过期时自动回到快照。通知唤醒和定时复查共用一次扫描，稳定头像降低采样频率。
- 闲置时按需读取微信和 QQ。通知、会话列表重绘与窗口变化会提前唤醒，监听不可用时自动恢复定时读取。多标签页复用同一轮读取。详见[闲置基准与 17 项失败核对](docs/features/aggregate-idle-3.1.md)。
- 在「妙妙小工具 → 界面与操作」查看挂载行数、切换与同步 P95、最近一次扫描耗时和增量更新次数。P95 取本页最近至多 80 次操作，切换统计从选择到确认，同步统计网页处理时间，均不包含串流画面到达。详细数据可在浏览器控制台调用 `window.selkiesAggregate.metrics()`。

验证当前源码可运行 `python3 -m unittest discover -s tests -p 'test_aggregate*.py'`，安装 Playwright 和 Chromium 后运行 `node tests/aggregate_browser_probe.js`。设置 `AGGREGATE_BENCHMARK=1` 运行离线性能对比，`AGGREGATE_SOURCE_DIR` 可指向另一版本的 `selkies-dashboard/src` 目录。测试不接入真实会话。

### 3.0.1

- 修复 QQ 自启动后被误判为离线、看门狗反复拉起的问题。健康检查同时识别安装路径与快捷入口，排除渲染等子进程。
- 桌面与看门狗并发启动同一应用时只启动一次。若此前为规避此问题设置了 `WATCHDOG_RESTART_QQ=false`，升级后可改回 `true`。
- 为 QQ 显式安装 `libsecret-1-0`。
- 3.0.1 镜像修订版修复 ARM64 拖到底栏后无法下载文件的问题。简体中文桌面下，显式指定日文、韩文或繁体中文时会选用对应地区的字形。已拉取首版镜像的用户请重新拉取并重建容器，保留原有的 `/config`。

### 3.0.0

聚合模式正式版包含微信和 QQ 混合会话列表、右键菜单、未读跳转、会话拖放转发与底栏下载。继续沿用原有的 `/config` 挂载和桌面设置，首次启用聚合可从「妙妙小工具」切换。

### 2.12.5

- 左上展开条距页面顶部至少 46 px，避开客户端状态点。网页、连接等待区和容器 X11 根窗口使用相同的中性灰网格。
- 免打扰未读用灰色，普通未读用红色。快速切换时延续玻璃扫光，按目标应用渐变换色，按系统的减少动态效果选项停用动效。
- 后台扫描与前台点击独立执行。从可识别的微信文章窗口返回时，会重新核对主窗、会话内容和邻行。一次操作最多点击一次，避免重复激活。
- 文件拖到会话上可转发，拖到底部工具栏可下载到本机。

### 2.12.4

- 聚合栏贴左，聊天区四角使用圆角遮罩，底层为中性灰网格。微信使用绿色，QQ 使用蓝色。切换会话时按目标平台播放玻璃扫光，系统开启减少动态效果时跳过。
- 可识别的 @ 提醒、红包和群公告在摘要中标红。会话与搜索框提供右键菜单。未读跳转、平台红点和网页标题共同使用已确认的阅读状态。
- 搜索框补足左侧间距，网速与 RTT 合并成一行。工具栏下方左红点表示传输异常或丢帧，右紫点表示画面卡顿。中线橙色表示鼠标在页面内，彩虹色表示动态节流。
- 主窗标题栏移出聊天区，保留弹窗操作。Selkies 的光标和热点延伸到本地控件。QQ 头像更新时保留可确认身份的旧图，新图解码成功后再替换。身份无法确认时仍用首字占位。

### 2.12.3

- 聚合侧栏顶部保留收展、搜索和齿轮。通过齿轮打开「妙妙小工具」即可切换桌面。原生列表保留「返回聚合」。
- 展开时底部五个按钮共用一行。剪贴板和网络信息继续遵循原有开关。收起时改为单列，窄屏抽屉支持点空白处或按 Esc 关闭。
- 头像逐行复核，保留已确认的结果。长期空白的头像降低取图频率，手动刷新可立即重试。重复同步时复用已确认的图片，断线后自动补试损坏的平台角标。
- 侧栏、会话选中、工具面板和模式开关采用短过渡。动效遵循系统的减少动态效果偏好。见[界面与验证记录](docs/features/aggregate-2123.md)。

### 2.12.2

- 支持 Linux QQ 以嵌入式控件公开的最近会话列表。区分标题、时间和摘要，识别置顶、选中状态和头像区域。
- 聚合侧栏左上角可原位收展。齿轮直接定位到妙妙小工具，点「桌面」可退出聚合，定位会话时也能取消并退出。桌面恢复时优先保留正在使用的文件选择框和通话窗口。
- 微信会话名称用深墨绿，QQ 用深蓝。浅蓝选中底保留平台色和来源图标。见[聚合效果与验证范围](docs/features/aggregate-2122.md)。

### 2.12.1

- 微信和 QQ 共用一列会话。客户端明确标注的置顶会话排在前面并显示图钉，置顶组和普通组各自按最新消息排序。消息正文提到置顶不会改变排序。
- 兼容 QQ NT 主窗口名称、无障碍服务重复注册、无名称的多层最近会话列表与部分固定大小的主窗。找不到可核对的列表时，点击「QQ 未同步」可以打开原生会话页。
- 支持从微信自绘列表提取头像及识别 QQ 头像容器。头像在内存中短暂复用。行身份变化或无法确认时回退首字，避免同名、跨平台或翻页后串图。
- 仅依据客户端实际提供的标记读取置顶。仅用颜色表示的置顶状态、未挂载的会话和从未安全读取过的后台头像可能缺失。见[双端识别与头像验证](docs/features/aggregate-2121.md)。

### 2.12

- 妙妙小工具增加常驻模式开关。桌面保留分屏，聚合使用同一列微信和 QQ 会话，提供原生列表与 QQ 邮箱入口。
- 打开已补读的屏外会话时，支持的控件会直接跳到目标附近，核对实际行、相邻会话与窗口归属后再点击。列表无法直接定位时仍可逐页查找。身份无法确认时停止，避免点错。可用 `SELKIES_AGGREGATE_FAST_OPEN=false` 单独关闭快速定位。详见[快速切换与模式记忆验证](docs/features/aggregate-fast-open.md)。
- 后台补读会检查可用的滚动范围，避免把中途停顿误判为末尾。完成后优先直接回到原页，校验通过才合并结果。
- 上传通知按独立任务跟踪，暂停、取消、排队和等待重新选择文件时不显示“正在上传”。连续 90 秒没有新增字节时，改为短暂的“上传结果待确认”。可以在上传面板查看实际结果。旧版 WebSocket 上传会按文件顺序发送首尾帧。

### 2.11

- 面向 720P / 1080P 小屏改善小字号可读性。容器加入原始 HarmonyOS Sans SC Regular / Medium / Bold 字体，保留 Noto 多语言与彩色表情后备；构建时校验官方字体包与文件的 SHA256。
- 修复画布抗锯齿依据显示模式猜测缩放比例的问题，改为检查实际源像素与显示像素；修复居中画面落在半个物理像素的位置，输入覆盖层同步对齐。
- 控制区正文与操作文案提升至 13px，辅助信息至少 12px；提高文字底板对比度，移除小字的模糊阴影，窄窗口采用换行以保留字号。
- 提供 MiSans / HarmonyOS / Noto 的实际 12–16px 字体样本、字体选型依据与部署验收方法，见 [低分辨率字体说明](docs/ops/low-resolution-fonts-2.11.md)。

### 2.10

- 改善字体渲染：容器使用 Noto 字体回退、灰度抗锯齿与轻度 Hinting；避免正文使用低分辨率位图字形，保留彩色表情。
- 修正连接及 DPI 调整时强制恢复 `hintfull` / RGB、覆盖 Xresources 与 Xsettings 的问题。字体策略在应用启动前及后续缩放时保持一致，保留已有 DPI、主题和光标设置。
- 统一浏览器侧 PIN、控制栏、通知、上传与下载页的系统字体、控件继承和字重，移除空闲时强制降低画布采样质量的覆盖规则。
- 原有码率、编码器和显示缩放保持原值；目标是更柔和、均匀的文字轮廓，未声称复刻 macOS 光栅化。部署与验证见 [字体渲染说明](docs/ops/font-rendering-2.10.md)。

### 2.09

- 修正全帧 H.264 的消息类型和 Annex-B 包头，恢复视频解码并避免视频数据进入音频通道。
- 统一桌面应用和 Selkies 的 PulseAudio 连接地址，恢复桌面音频回传与虚拟麦克风通道。
- QQ 默认关闭硬件视频解码。MPEG‑4 Part 2（`mp4v`）播放支持仍取决于 QQ 内置解码器。

### 2.08

- Rust 运行时扩展：有界音频 Ring Buffer、XTEST 键盘注入 FFI；本地链接、Session/PIN/Auth、Preferences、休眠管理及文件上传、下载复制/缓存/HTTP 流统一到 Tokio/Axum Sidecar，由 s6 监督。Python 保留 XDND 选择/几何适配、诊断日志、发现接口及 IME、WebSocket 主业务。
- 传输与控制隔离：Tokio 2 个异步 worker、最多 16 个阻塞 worker，上传分片、下载准备、下载发送分别限并发，文件校验单 worker。下载缓存初始化失败仅禁用原生下载，不阻断登录；下载令牌拒绝并发重复消费，关闭连接释放任务。
- 音频回调合并唤醒、分批消费，慢客户端仅丢弃过期音频；音频设备探测和采集启停使用独立单线程 Executor。休眠记录进程启动身份，唤醒失败不虚报成功，watchdog 不重启正常冻结的桌面。详情见 [Rust 运行时迁移与验收](docs/ops/rust-runtime-2.08.md)。

- 实时链路保护：视频采集启停使用专用 2 线程 Executor；通知服务降低 CPU 调度优先级，本地链接请求不再进入独立 Python HTTP 服务。

- 降低后台轮询密度：Process Watchdog 从 10 秒调整为 20 秒；通知窗口回退扫描从 1.2 秒调整为 3 秒；空闲焦点检查调整为 5 秒；局域网发现状态轮询调整为 5 秒。
- 局域网发现关闭时不再创建 Zeroconf 实例，避免无效的 mDNS socket / 线程常驻。
- Notification Bridge 在音频事件检测关闭时不再创建空转音频线程。完整服务审计与 NAS 测量方法见 [运行时开销审计](docs/ops/runtime-overhead-audit-2.06.md)。
- 输入法候选窗锚点跟随远端画面的点击或触摸位置，画面缩放、窗口尺寸及可见视口变化后重新定位；组词期间保持位置稳定。定位模块独立加载，沿用现有输入焦点、候选提交、发送队列和剪贴板实现。范围与验证见 [候选窗定位修复](docs/ops/ime-candidate-position.md)。

### 2.02

- 视频帧反馈与静态画质补绘（Paint-over）的选择会保存为视频偏好，刷新或重连后恢复；主屏和副屏分别保存。服务端能力和管理员限制仍优先。

### 2.01

- 侧边栏可实时切换 H.265 / AV1 静态画质补绘，支持跟随视频设置、开启或关闭，无需刷新页面或重建采集。界面区分所选模式与当前实际状态；H.264 和旧服务端暂不提供此热切换。

### 2.00

- 增加视频帧反馈，可选关闭、仅观测或自适应帧率；主控可在侧边栏切换，默认关闭。反馈分别观察接收、解码和绘制进度，并在受支持的 H.265 / AV1 会话中按持续积压调整帧率；H.264 最多提供观测。
- 完善流状态、背压和编码诊断，并加固中文输入和剪贴板传输。使用条件与验证范围见 [视频帧反馈说明](docs/ops/frame-feedback.md)；实际硬件、网络与客户端收益仍需在目标环境测量。

### 更早的更新

- **1.90–1.93**：加入 AV1 推流与能力检查，改进画面冻结检测、解码恢复和连接状态提示。详见 [AV1 接入](docs/ops/av1-1.90.md)、[AV1 验收](docs/ops/av1-validation.md)和 [画面恢复](docs/ops/stream-health-1.93.md)。
- **1.86–1.89**：增加 H.265 推流及视频设置持久化，完善输入法恢复与小工具分组。详见 [中文输入修复](docs/ops/ime-recovery-1.88.md)。
- **1.80–1.85**：完善动态节流、深度休眠、中文输入和剪贴板可靠性，并加入 AMD 图形支持。详见 [节流设置](docs/ops/throttle-preferences-1.83.md)及 [输入与剪贴板加固](docs/ops/input-clipboard-environment-hardening.md)。
- **更早版本**：逐步加入会话接管、文件传输、通知、分屏和界面改进；具体变更可查阅 Git 历史及 `docs/`。

## 快速开始

当前维护分支为 `AXiVer`。此前的 Intel 版本保存在 `_intel`，更早的备份保存在 `_AMDGPU`。

### 拉取发布镜像

Linux AMD64 和 ARM64 共用以下标签，Docker 会自动选择对应架构。下方启动示例使用本地短名。

```bash
docker pull ghcr.io/jdui/wechat-selkies:3.1.5
docker tag ghcr.io/jdui/wechat-selkies:3.1.5 wechat-selkies:3.1.5
```

### 构建 AMD 镜像

本分支使用 Mesa `radeonsi` 驱动。全帧 H.264、HEVC 和 AV1 共用 Pixelflux 2.2.3，H.264 支持实时帧率和 Paint-over 热更新。启动时自动选择 AMD 渲染节点并检查 H.264 编码能力，无可用硬件时使用 CPU。H.264 运行时初始化失败不会静默切回旧 ABI。AV1 会单独检查设备和客户端能力，失败时回退 H.264。

硬件编码与客户端解码效果取决于目标设备。详见 [AMD 图形支持说明](docs/ops/amd-780m.md)、[H.264 迁移说明](docs/ops/h264-pixelflux-2.2.3.md)及 [AV1 接入说明](docs/ops/av1-1.90.md)。

以下命令在仓库目录中构建当前源码。运行本地构建时，请把后续启动命令和 Compose 示例的镜像名替换为 `wechat-selkies:3.1.12`。离线包可用 `docker load -i 文件名.tar` 导入，启动时使用导入的镜像标签。

```bash
docker build -t wechat-selkies:3.1.12 .
```

启动：

```bash
docker run -d \
  --name wechat-selkies \
  -p 3000:3000 \
  -p 3001:3001 \
  -v ./config:/config \
  --device /dev/dri:/dev/dri \
  -e PASSWORD=1234 \
  --shm-size=1g \
  --restart unless-stopped \
  wechat-selkies:3.1.5
```

访问：

- HTTP：`http://localhost:3000`
- HTTPS：`https://localhost:3001`

### 使用 docker compose

仓库已包含 `docker-compose.yml`，调整环境变量后构建并启动：

```bash
docker compose up -d --build
```

仓库内的 Compose 配置会同时启动 `axisnsbox-discovery` 发现 sidecar。该 sidecar 使用 host 网络发布 mDNS，业务容器仍保持 bridge 网络。

常用配置示例：

```yaml
services:
  wechat-selkies:
    image: wechat-selkies:3.1.5
    container_name: wechat-selkies
    init: true
    ports:
      - "3000:3000"
      - "3001:3001"
    volumes:
      - ./config:/config
    devices:
      - /dev/dri:/dev/dri
    environment:
      - PUID=1000
      - PGID=100
      - TZ=Asia/Shanghai
      - PASSWORD=1234
      - AUTO_START_WECHAT=true
      - AUTO_START_QQ=false
      - SELKIES_SESSION_MODE=pin-takeover
      - CUSTOM_WS_PORT=8081
      - WATCHDOG_AUDIO=true
      - SELKIES_VIDEO_CORRUPTION_WATCHDOG=false
      - SELKIES_ENCODER=x264enc,h265enc,av1enc
      - SELKIES_DEFAULT_ENCODER=x264enc
      - SELKIES_DISABLE_GAMEPAD=true
      - SELKIES_DYNAMIC_THROTTLE=true
      - SELKIES_DYNAMIC_THROTTLE_MODE=idle-low-occupancy
      - SELKIES_DYNAMIC_LOW_LATENCY_FPS=2
      - SELKIES_DYNAMIC_LOW_LATENCY_HOLD_MS=15000
      - SELKIES_ADAPTIVE_SLEEP_IDLE_SECONDS=3600
      - SELKIES_ADAPTIVE_SLEEP_CHECK_SECONDS=5
    mem_reservation: "2g"
    mem_limit: "8g"
    shm_size: "2gb"
    restart: unless-stopped
```

## 重要配置

| 变量名 | 默认值 | 说明 |
| --- | --- | --- |
| `PASSWORD` | 空 | PIN 登录密码；为空时保持无 PIN 兼容模式 |
| `CUSTOM_USER` | 空 | 旧配置兼容字段，PIN 模式下不需要填写 |
| `PUID` | `1000` | 容器用户 ID |
| `PGID` | `100` | 容器用户组 ID |
| `TZ` | `Asia/Shanghai` | 时区 |
| `SELKIES_HTTP_PORT` | `3000` | Compose 发布到宿主机的 HTTP 端口 |
| `SELKIES_HTTPS_PORT` | `3001` | Compose 发布到宿主机的 HTTPS 端口，也是默认广播端口 |
| `SELKIES_LAN_DISCOVERY_DEFAULT_ENABLED` | `false` | 首次运行且尚无持久化设置时是否默认开启局域网广播 |
| `SELKIES_LAN_DISCOVERY_DEFAULT_NAME` | `AXISNSBOX-000` | 首次运行的默认广播名 |
| `SELKIES_LAN_ADVERTISE_ADDRESS` | 自动检测 | 多网卡宿主机可显式指定需要广播的局域网 IPv4 地址 |
| `AUTO_START_WECHAT` | `true` | 自动启动微信 |
| `AUTO_START_QQ` | `false` | 自动启动 QQ |
| `PROCESS_WATCHDOG` | `true` | 启用进程看门狗 |
| `WATCHDOG_INTERVAL` | `10` | 看门狗检查间隔，单位秒 |
| `WATCHDOG_TRAY` | `false` | 是否自动拉起托盘进程 |
| `WATCHDOG_RESTART_WECHAT` | `true` | 微信退出后自动重启 |
| `WATCHDOG_RESTART_QQ` | `true` | QQ 退出后自动重启 |
| `X11_WATCHDOG` | `true` | 启用 X11 健康检查 |
| `X11_WATCHDOG_FAIL_THRESHOLD` | `6` | X11 连续失败后触发恢复的阈值 |
| `SELKIES_SESSION_MODE` | `pin-takeover` | PIN 接管会话模式 |
| `SELKIES_SESSION_STATE_PATH` | `/run/selkies-active-session.json` | 当前活动会话状态文件 |
| `SELKIES_SESSION_AUTH_PORT` | `38082` | 会话校验桥接服务端口 |
| `SELKIES_VIDEO_CORRUPTION_WATCHDOG` | `false` | 启用视频乱块 / 卡流 watchdog；默认关闭，避免推流恢复通知打扰 |
| `SELKIES_VIDEO_SOFT_RECOVER_LIMIT` | `2` | 软恢复失败次数超过后才重修复 X11 |
| `SELKIES_VIDEO_RECOVER_COOLDOWN_MS` | `120000` | 视频恢复冷却时间 |
| `SELKIES_ENABLE_BINARY_CLIPBOARD` | `true` | 启用二进制剪贴板 |
| `SELKIES_PASTE_IMAGE` | `true` | 启用图片粘贴 |
| `SELKIES_PASTE_IMAGE_MAX_SIZE` | `20971520` | 图片粘贴大小上限 |
| `SELKIES_PASTE_IMAGE_AUTO_PASTE` | `true` | 写入远端剪贴板后自动 Ctrl+V |
| `SELKIES_XTEST_INPUT` | `true` | 已映射按键（回车、退格、空格等）通过 XTEST 注入；不影响中文整段提交；设为 `false` 回退旧按键路径 |
| `SELKIES_IME_PASTE_SHORTCUT` | `ctrl+v` | X11 中文提交使用的粘贴键，另支持 `ctrl+shift+v`、`shift+Insert` |
| `SELKIES_CLIPBOARD_DIAGNOSTICS` | `false` | 临时记录每次剪贴板格式列表；默认只记录格式变化，不记录内容 |
| `PERSIST_SYSTEM_IDENTITY` | `true` | 将容器系统标识保存在 `/config/.system-identity`，首次升级迁移说明见加固文档 |
| `WECHAT_PROXY_MODE` | `direct` | 微信启动时清除代理环境变量；`inherit` 保留环境代理，不控制 TUN/VPN/路由器 |
| `SELKIES_INPUT_QUEUE` | `true` | 每连接一条有序队列处理按键、剪贴板和 IO 重置，接收循环继续处理帧确认，避免打字期间画面暂停；设为 `false` 恢复串行处理 |
| `SELKIES_INPUT_QUEUE_MAX` | `256` | 输入积压告警水位（16–4096），超过后继续保序处理帧确认；合并相邻无按键鼠标移动，硬上限为 `max(4096, 水位×4)`，达到硬上限时关闭该过载连接，避免无限积压或静默丢弃按键 |
| `SELKIES_ENCODER` | `x264enc,h265enc,av1enc` | 允许编码器列表；AV1 还须通过服务端 GPU 与客户端能力探测 |
| `SELKIES_DEFAULT_ENCODER` | `x264enc` | 默认编码器；`x264enc` 为全帧 H.264，支持 VA-API 或 CPU 编码 |
| `SELKIES_DEFAULT_FRAMERATE` | `30` | 默认推流帧率 |
| `SELKIES_DEFAULT_USE_CPU` | `false` | 默认使用硬件编码；无可用 GPU 时由启动探测锁定 CPU，运行时编码初始化失败不会静默切换编码路径 |
| `SELKIES_DEFAULT_H264_STREAMING_MODE` | `true` | 默认开启 H264 streaming mode |
| `SELKIES_DEFAULT_H264_CRF` | `30` | 默认 H264 CRF |
| `SELKIES_DYNAMIC_THROTTLE` | `true` | 启用动态节流；`SELKIES_DYNAMIC_LOW_LATENCY` 仍作为兼容别名 |
| `SELKIES_DYNAMIC_THROTTLE_MODE` | `idle-low-occupancy` | 动态节流模式：`idle-low-bandwidth`、`idle-low-framerate` 或 `idle-low-occupancy` |
| `SELKIES_DYNAMIC_LOW_LATENCY_HOLD_MS` | `15000` | 最后一次交互后多久进入动态节流 |
| `SELKIES_DYNAMIC_LOW_LATENCY_FPS` | `2` | 低帧率模式发送帧率上限，可设置为 `1` 到 `120`；已有浏览器设置优先 |
| `SELKIES_DYNAMIC_LOW_LATENCY_H264_CRF` | `35` | 低带宽侧的 H264 CRF 默认值 |
| `SELKIES_DYNAMIC_LOW_LATENCY_SAMPLE_PERCENT` | `87` | 低带宽采样 / 带宽缩放下限 |
| `SELKIES_ADAPTIVE_SLEEP_IDLE_SECONDS` | `3600` | 自适应休眠默认待机秒数；界面可选 `60`、`900`、`1800`、`2700`、`3600` |
| `SELKIES_ADAPTIVE_SLEEP_CHECK_SECONDS` | `5` | 自适应休眠检查间隔 |
| `SELKIES_AUTO_SPLIT` | `false` | 自动分屏首次默认值；超过 `4:3` / `3:4` 阈值时分屏，阈值内全部全屏；界面修改后写入 `/config/state/notification-bridge.json` 持久保存 |
| `SELKIES_CONTAINER_SLEEP` | `false` | 启用 PIN 驱动的深度休眠，暂停微信 / QQ 等工作进程；compose 示例中已开启，但只有设置 `PASSWORD` 后才会实际生效 |
| `SELKIES_HIDDEN_STREAM_IDLE_SECONDS` | `60` | 所有页面隐藏后停止音视频采集的等待秒数；页面可见时恢复。`0` 禁用此快捷策略，回到自适应休眠设置 |
| `SELKIES_CONTAINER_SLEEP_IDLE_SECONDS` | `180` | 旧版兜底值；启用自适应休眠后以界面选择的待机时间为准 |
| `SELKIES_CONTAINER_SLEEP_STARTUP_GRACE_SECONDS` | `180` | 容器启动后多久以内不进入内部休眠，避免刚启动就睡眠 |
| `SELKIES_STREAM_WAIT_THRESHOLD_MS` | `35000` | 长时间等待视频流时触发恢复 |
| `SELKIES_STREAM_RECOVER_COOLDOWN_MS` | `120000` | 页面级恢复冷却时间 |
| `SELKIES_STREAM_REBUILD_MAX_MS` | `24000` | 「正在重建视频流」提示的硬超时，到点强制收尾，防止卡在重建状态 |
| `SELKIES_STREAM_RECOVER_HARD_STAGES` | `2` | 轻量恢复失败后继续尝试的就地管线重启次数（不刷新页面） |
| `SELKIES_PAGE_STALL_RELOAD_MIN_RECOVERS` | `2` | 允许整页重置前必须先失败的就地恢复次数 |
| `SELKIES_FULL_RESET_GRACE_MS` | `9000` | 整页重置预约后的宽限期，期间恢复则自动取消 |
| `SELKIES_RECOVER_LADDER_RESET_MS` | `120000` | 推流持续健康多久后把恢复阶梯归零 |
| `SELKIES_LOCAL_LINK_OPEN` | `true` | 启用链接本地打开确认 |
| `LOCAL_LINK_BRIDGE_PORT` | `38080` | 本地链接桥接端口 |
| `LOCAL_LINK_BRIDGE_ALLOWED_SCHEMES` | `http,https,mailto` | 允许处理的链接协议 |
| `DRI_NODE` | `auto` | 自动选择通过 H.264 编码能力探测的 AMD 渲染节点；可指定 `/dev/dri/renderD128` 等实际路径 |
| `LIBVA_DRIVER_NAME` | `radeonsi` | AMD 使用 Mesa；启动探测成功后也会覆盖迁移配置残留的 `iHD` / `i965`。旧 `INTEL_VAAPI_DRIVER` 不再使用 |
| `QQ_EXTRA_FLAGS` | 见 `docker-compose.yml` | QQ 启动附加参数 |
| `QQ_NICE_LEVEL` | `-2` | QQ 进程优先级 |
| `QQ_WATCHDOG_HANG_DETECT` | `true` | 启用 QQ 卡死检测 |
| `QQ_WATCHDOG_FAIL_THRESHOLD` | `3` | QQ 连续检测失败后重启 |

## 独立文件上传（1.57）

选择或拖放文件后，桥接层会阻止文件进入旧 WebSocket 链路，自动在当前页面打开 `/uploader/` 浮窗并交给新上传模块处理。浮窗关闭只会隐藏并保留 iframe、Worker 和队列，之后可通过侧边栏的“上传文件”按钮重新打开；关闭回退时该按钮使用独立上传面板，开启回退时则交给 Selkies 原生上传链路。默认 512KiB 分片用于兼容常见外网代理的 1MiB 请求体限制，同时保留 `SELKIES_UPLOAD_CHUNK_SIZE` 覆盖能力。每个分片 PUT 有 45 秒超时，并按网络异常、408/425/429/5xx 等分类退避重试；最终失败会提示检查外网代理或启用【回退旧版上传工具】。Worker 会发送有界、去除 token 的 attempt/success/failure/retry 诊断。文件读取、分片、重试和速度统计运行在 Dedicated Worker 中，分片通过独立 HTTP sidecar 发送，不再进入 Selkies 主数据 WebSocket；刷新后需要重新选择同名、同大小文件以恢复本地 `File` 引用。若 PIN/session epoch 被其他客户端接管，旧任务会停止并发分片、废弃旧 session 后刷新 token 自动重建，连续接管达到上限时会给出明确提示。

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `SELKIES_UPLOAD_ENABLED` | `true` | 启用独立上传 sidecar，并自动接管原文件上传操作 |
| `SELKIES_UPLOAD_DIR` | `/config/uploads` | 上传根目录及 `.staging` 所在目录 |
| `SELKIES_DOWNLOAD_ROOT` | `/config` | 下载文件浏览根目录；默认仅浏览 `/config`，自定义绝对路径仍可用；`FILE_MANAGER_PATH` 仍用于旧版上传 |
| `SELKIES_DROP_DOWNLOAD_ENABLED` | `true` | 从容器桌面拖文件到快捷 Bar 后下载；同时遵守 `SELKIES_FILE_TRANSFERS` 的 download 开关和 `HARDEN_DESKTOP` |
| `SELKIES_DROP_SOURCE_ROOTS` | 自动识别常用目录及微信/QQ附件目录 | 未设置时包含 `/config/{Desktop,Downloads,Documents,uploads,xwechat_files}`，并动态识别 `/config/.config/QQ/nt_qq_*/nt_data` 等布局下的 `File/Pic/Video/Ptt/Emoji` 附件子目录；显式设置时仅使用指定的冒号分隔目录，不读取整个 QQ 账号配置目录 |
| `SELKIES_DROP_CACHE` | `/run/selkies-drop-cache` | 私有临时缓存，必须位于 `SELKIES_DOWNLOAD_ROOT` 外；重启时清除旧缓存，不可映射为 nginx 静态目录 |
| `SELKIES_DROP_MAX_FILE_BYTES` | `2147483648` | 单文件上限 2 GiB；每次仅接收一个普通文件 |
| `SELKIES_DROP_MAX_CACHE_BYTES` | `4294967296` | 缓存总量上限 4 GiB，包含复制中的预留容量 |
| `SELKIES_DROP_MAX_JOBS` | `4` | 活动任务与待清理任务总数上限；同一时间仅准备一个文件 |
| `SELKIES_DROP_MIN_FREE_BYTES` | `268435456` | 复制后至少保留 256 MiB 空间 |
| `SELKIES_DROP_TTL_SECONDS` | `300` | 就绪凭证有效 300 秒；传输完成后 15 秒清理，活动响应不被 TTL 清理 |
| `SELKIES_DROP_PREPARE_TIMEOUT_SECONDS` | `3600` | 文件准备最长 1 小时；就绪后才开始计算下载凭证 TTL |

容器文件拖到快捷 Bar 的发光区域后松开，会准备临时副本并由当前浏览器下载，不打开 `/files/`。文件应来自支持 X11 XDND `text/uri-list` 的应用；微信/QQ 若仅提供应用内部消息、网页 URL 或没有文件 URI，无法直接下载，请先将附件保存到上表的来源目录再拖动。目录、文本和多文件同时拖动会被拒绝。提示“下载已触发”表示浏览器请求已经启动，最终保存位置和下载许可由浏览器控制。

自定义缓存必须是专用目录；已有目录只允许包含本功能标记与随机命名的缓存文件，不能使用 `/tmp`、`/run` 等共享目录。禁用此功能可设 `SELKIES_DROP_DOWNLOAD_ENABLED=false`；回滚只需恢复此前镜像，不影响源文件及普通下载目录。
| `SELKIES_UPLOAD_MAX_FILE_SIZE` | `2147483648` | 单文件最大字节数 |
| `SELKIES_UPLOAD_CHUNK_SIZE` | `524288` | HTTP 分片大小，范围 64 KiB–64 MiB；可按外网代理限制覆盖 |
| `SELKIES_UPLOAD_MAX_CONCURRENCY` | `3` | sidecar 同时接收的最大分片数 |
| `SELKIES_UPLOAD_TOKEN_TTL_SECONDS` | `300` | 上传 token 有效期 |
| `SELKIES_UPLOAD_RESUME_ENABLED` | `true` | 允许从 `.staging` 元数据恢复 |
| `SELKIES_UPLOAD_CHECKSUM_ENABLED` | `true` | 允许 BLAKE3/SHA-256 完成校验 |
| `SELKIES_UPLOAD_ALLOW_OVERWRITE` | `false` | token 是否允许覆盖已存在文件 |
| `SELKIES_UPLOAD_MIN_FREE_BYTES` | `268435456` | 上传开始后必须保留的磁盘空间 |
| `SELKIES_UPLOAD_ALLOWED_SUBDIRS` | 空 | 可选的逗号分隔目标子目录白名单 |
| `SELKIES_LEGACY_UPLOAD_ENABLED` | `false` | 启用旧 WebSocket 上传兼容包装 |
| `SELKIES_UPLOAD_DIAGNOSTICS_MAX_BYTES` | `524288` | `upload-diagnostics.jsonl` 单文件上限（512 KiB），超出即滚动 |
| `SELKIES_UPLOAD_DIAGNOSTICS_ARCHIVES` | `3` | 保留的滚动归档份数（`.1` / `.2` / `.3`） |
| `SELKIES_UPLOAD_DIAGNOSTICS_KEEP_SAMPLES` | `false` | 是否保留周期性 `*-sample` 心跳采样；默认丢弃以避免日志膨胀 |
| `SELKIES_UPLOAD_DIAGNOSTICS_RETENTION_DAYS` | `7` | 按天归档的保留天数 |

下载目录由 nginx 的 `abc` 用户读取，以便访问微信私有目录；`ssl` 和根级隐藏目录不会通过下载入口暴露，访问下载仍必须通过 PIN 鉴权。

“妙妙小工具”中的“回退旧版上传工具”开关默认关闭并持久化到当前页面。开启后，桥接层不会阻止 `change`/拖放/侧边栏“上传文件”请求，文件继续走 Selkies 原生 WebSocket 上传；关闭后，侧边栏“上传文件”按钮打开当前页面的独立上传面板。同时按需安装旧链路的读取 backpressure 和传输队列包装。

## 局域网发现广播（1.48）

- 打开左侧侧边栏的【妙妙小工具】，启用“局域网广播”后即可编辑广播名。
- 广播名默认为 `AXISNSBOX-000`，允许 1–32 位英文字母、数字、下划线和连字符；保存时会转成大写。
- 服务以 `_axisnsbox._tcp.local` 类型发布，端口为 `SELKIES_HTTPS_PORT`，配置变化通常会在约 1 秒内生效。
- 客户端发现候选地址后，应请求 `/.well-known/axisnsbox` 验证 `service` 是否为 `wechat-selkies`，再跳转到返回的 HTTPS 端口。
- `axisnsbox-discovery` 使用 `network_mode: host`，主要面向 Linux/NAS 宿主机；如果防火墙阻止 UDP 5353 或局域网禁用了组播，mDNS 将不可见。多网卡环境可给 sidecar 设置 `SELKIES_LAN_ADVERTISE_ADDRESS`。
- 广播开关和名称持久化在 `./config/state/notification-bridge.json`，升级或重启容器后会保留。

若不使用 Compose，业务容器启动后还需要用同一个镜像启动发现 sidecar：

```bash
docker run -d \
  --name axisnsbox-discovery \
  --network host \
  -v ./config:/config \
  --entrypoint python3 \
  --restart unless-stopped \
  wechat-selkies:3.1.5 \
  -u /scripts/lan_discovery_service.py
```

诊断日志位于 `/config/logs/upload-sidecar.log` 和 `/config/logs/upload-diagnostics.jsonl`。浏览器端仅记录异常事件(长任务、连接关闭、页面重载、上传失败等)，`*-sample` 周期心跳采样默认丢弃(`SELKIES_UPLOAD_DIAGNOSTICS_KEEP_SAMPLES=true` 可恢复)；`upload-diagnostics.jsonl` 单文件上限 512 KiB，超出即滚动为 `.1` / `.2` / `.3`(`SELKIES_UPLOAD_DIAGNOSTICS_MAX_BYTES` / `..._ARCHIVES`)，同时按天归档为 `upload-diagnostics.jsonl.YYYYMMDD`，默认保留最近 7 天(`SELKIES_UPLOAD_DIAGNOSTICS_RETENTION_DAYS`)。详细安全边界、API 与迁移说明见 `docs/upload-architecture-1.45.md`。

## 会话规则

设置 `PASSWORD` 后：

- 第一次输入 PIN 的浏览器成为当前活动会话。
- 当前活动会话刷新页面可以继续使用，不需要重新输入 PIN。
- 旧电脑、睡眠唤醒电脑、旧浏览器标签页自动重连时，不会抢占当前活动会话，会返回 PIN 页面。
- 另一台电脑主动输入 PIN 后，会成为新的活动会话，旧会话被踢回 PIN 页面。

未设置 `PASSWORD` 时，保持无 PIN 的兼容行为。

## 视频恢复策略

视频异常时按分级阶梯自动恢复，原则是**先就地重建、非必要不整页刷新**：

1. **轻量重建**：清理客户端解码状态并触发 Selkies 流恢复事件（`RESET_IO_MODULES` + `FORCE_STREAM_RECOVER`），不动页面生命周期。
2. **就地重启管线**：轻量重建无效后，就地执行 `STOP_VIDEO` / `STOP_AUDIO` → `RESET_IO_MODULES` → `FORCE_STREAM_RECOVER` → `START_VIDEO` / `START_AUDIO`，保留 WebSocket 会话、剪贴板与 UI 状态，**不刷新页面**。
3. **提示人工**：阶梯走完后给出提示，等待手动点击侧边栏的“重修复推流与 X11”。
4. **整页重置（最后手段）**：仅在卡顿超过 `SELKIES_PAGE_STALL_RELOAD_THRESHOLD_MS` 且已失败至少 `SELKIES_PAGE_STALL_RELOAD_MIN_RECOVERS` 次就地恢复后才考虑；即便如此也只是**预约**刷新，并留 `SELKIES_FULL_RESET_GRACE_MS` 宽限期，画面在宽限期内恢复会自动取消刷新。

配套的防卡死措施：

- 任何“正在重建视频流 / 正在重启推流系统”提示都有 `SELKIES_STREAM_REBUILD_MAX_MS` 硬超时，到点强制收尾并复位恢复状态，不会长期挂在页面上。
- 帧恢复更新、视频管线恢复、推流恢复成功都会立即关闭重建提示并取消已预约的整页刷新。
- 等待状态检测会排除页面自身注入的活动横幅等层，避免把提示文案本身误判成“等待视频流”而导致自锁。
- 推流持续健康 `SELKIES_RECOVER_LADDER_RESET_MS` 后，恢复阶梯归零，下次故障重新获得完整的自动重建次数。

所有恢复动作都有冷却时间，避免循环重启影响微信 / QQ 窗口。页面中仍保留手动按钮“重修复推流与 X11”。

## 通知中心

- 右侧通知中心集中收纳微信、QQ、剪板、系统、工具、客户端和链接事件，并保留顶部未读/历史数量。
- 顶部带宽摘要仍显示当前推流上传/下载速率和 24 小时估算流量，但“今日推流流量统计”不会再进入通知历史。
- 剪板、系统、工具、音频、客户端、链接等同类抬头通知会在 1 分钟内合并为最新信息，倒计时以最后一条出现时间重新计算。
- 收纳按钮位于右侧上方三分之一处，列表滚动条与通知中心深色界面保持统一。

## 动态节流与自适应休眠

- 动态节流用于“网页还开着但暂时不操作”的场景。它可选择低带宽、低帧率或低占用模式，主要降低浏览器解码 / 渲染负载和 NAS 出站带宽。
- H.264、HEVC 和 AV1 使用全帧采集。共享观看恢复时优先请求关键帧，避免仅为静态桌面上的新观看者重启控制端采集。
- 自适应休眠按所有客户端的键鼠交互判断，可选择 1、15、30、45、60 分钟待机时间。
- 达到待机时间后会推送 60 秒全屏逐渐变暗的确认遮罩；鼠标点击或任意按键会解除遮罩并重置倒计时。
- 警告后超过 60 秒仍无交互时，`SELKIES_CONTAINER_SLEEP=true` 会进入深度休眠，以 `SIGSTOP` 暂停微信 / QQ / 桌面 / 推流等工作进程，只保留登录页、鉴权、唤醒及必要监督服务。输入 PIN 后以 `SIGCONT` 恢复。页面隐藏 60 秒后的采集暂停是另一项普通静息优化，不提前进入深度休眠。
- PIN 页面只有在容器确实休眠时才会在背景显示“容器等待唤醒”。
- 深度休眠期间微信 / QQ 暂停，不实时收消息；普通静息仍正常收消息。暂停进程保留内存以便快速恢复，不等于释放全部内存。只在停止采集时释放 Selkies 的闲置资源，不强制清理宿主机缓存。

## 侧边栏和快捷键

- 左侧窄条按钮是 Selkies 原生侧边栏抽屉按钮。
- `Alt + M` 可以打开 / 关闭左侧侧边栏。
- 全屏、分屏、剪贴板、微信、QQ 和底部 Dock 按钮不会被强行移动到左侧。

## 构建

本地构建：

```bash
docker build -t wechat-selkies:3.1.12 .
```

请使用支持 Dockerfile 1.19 的 BuildKit / buildx。默认镜像完整内置微信、QQ、输入与无障碍支持、字体、音视频组件和 AMD 驱动用户态库（AMD64）。普通启动无需补装这些组件。构建阶段只导出最终文件系统，微信、QQ 和字体独立分层，避免把旧版库、过期的包索引和编译环境带到 NAS。

- `KEEP_BUILD_TOOLS` 默认为 `false`。若还需要在容器内开发 Selkies 或运行 Docker-in-Docker，构建时加 `--build-arg KEEP_BUILD_TOOLS=true` 保留上游附带的工具。此参数只保留基础镜像中已有的内容。默认镜像不提供内嵌 Docker 服务，宿主机的 Docker 和 Compose 使用方式不变。

- `TARGETPLATFORM` / `BUILDPLATFORM` 由 BuildKit 注入。未指定目标平台时按基础镜像架构选择微信和 QQ 安装包。
- `QQ_LOCAL_URL`：可选，指定 QQ `.deb` 的下载镜像地址，覆盖官方 CDN。
- `RUNTIME_BASE`：默认 `app-base`（完整构建）。本机已有同架构的 `wechat-selkies:1.84` 时，可用 `docker build --build-arg RUNTIME_BASE=wechat-selkies:1.84 -t wechat-selkies:3.1.12 .` 复用微信 / QQ 安装层，安装 AMD Mesa 驱动并构建当前源码覆盖层和上传组件。

默认构建从腾讯获取 QQ 3.2.36 的临时下载链接，按架构校验 SHA-256。若构建网络无法访问腾讯服务，可用 `QQ_LOCAL_URL` 指向已自行校验的同架构安装包。示例使用本地 HTTP 服务。

```bash
# 例：从 1.59 镜像导出 QQ 包并起一个临时 HTTP 源
docker run --rm -v "$PWD/vendor:/out" --entrypoint bash wechat-selkies:1.59 -c '
  mkdir -p /tmp/b/DEBIAN /tmp/b/opt && cp -a /opt/QQ /tmp/b/opt/ &&
  sed -n "/^Package: linuxqq$/,/^$/p" /var/lib/dpkg/status | grep -vE "^(Status|Installed-Size)" > /tmp/b/DEBIAN/control &&
  for s in preinst postinst prerm postrm; do [ -f /var/lib/dpkg/info/linuxqq.$s ] && cp /var/lib/dpkg/info/linuxqq.$s /tmp/b/DEBIAN/$s; done &&
  dpkg-deb -Zgzip --build /tmp/b /out/linuxqq.deb'

python3 -m http.server 8899 --directory vendor &
docker build --build-arg QQ_LOCAL_URL="http://host.docker.internal:8899/linuxqq.deb" -t wechat-selkies:3.1.12 .
```

导出镜像：

```bash
docker save -o wechat-selkies-3.1.12-amd.tar wechat-selkies:3.1.12
```

仓库根目录的 `.dockerignore` 采用白名单，只放行 `Dockerfile`、`root/`、`upload-sidecar/` 以及构建用的 QQ、字体安装和镜像精简脚本，避免把 Release 的 `.tar` 包和客户端构建产物传进构建上下文。

## 故障排查

查看日志：

```bash
docker compose logs -f wechat-selkies
```

常见处理：

- 无法访问页面：确认端口 `3000` / `3001` 未被占用，并检查容器是否运行。
- 升级后菜单或窗口行为异常：可清空挂载目录下的 Openbox 配置，例如 `./config/.config/openbox`。
- 图片粘贴不可用：需要 HTTPS 或 localhost，并确认浏览器允许剪贴板权限。
- 硬件编码异常：确认宿主机存在 `/dev/dri/renderD128`，或临时设置 `SELKIES_DEFAULT_USE_CPU=true`。
- 画面持续异常：先使用页面内恢复按钮；如果频繁发生，查看 `/config/logs` 下的 watchdog 和 Selkies 日志。

## 目录结构

```text
wechat-selkies/
├── docker-compose.yml
├── Dockerfile
├── LICENSE
├── README.md
├── docs/
├── scripts/
└── root/
    ├── defaults/
    ├── etc/
    ├── scripts/
    └── usr/share/selkies/selkies-dashboard/
```

## 字体与第三方许可

容器桌面使用 **HarmonyOS Sans SC**。Copyright 2021 Huawei Device Co., Ltd. 字体按 **HarmonyOS Sans Fonts License Agreement** 随软件提供，独立于项目代码许可；字体文件保持原样。镜像内保留原始许可 `/usr/share/doc/harmonyos-sans/LICENSE.txt`，界面“妙妙小工具”底部提供字体与授权说明。[完整字体许可](root/usr/share/selkies/selkies-dashboard/third-party-fonts.html)与[官方字体介绍](https://developer.huawei.com/consumer/cn/doc/design-guides/font-0000001828772001/)。

Noto 字体继续由发行版包提供，其许可与版权信息保留在镜像的 `/usr/share/doc/fonts-noto-*` 中。浏览器控制界面使用客户端本地字体，不要求下载中文 Web Font。

## 说明

本项目与腾讯公司无关联。微信和 QQ 的商标、名称及客户端版权归腾讯公司所有。本项目仅用于个人学习、研究和自用部署，使用者应自行遵守相关服务条款和当地法律法规。

## 相关链接

- [Selkies WebRTC](https://github.com/selkies-project)
- [LinuxServer.io baseimage-selkies](https://github.com/linuxserver/docker-baseimage-selkies)
- [微信 Linux](https://linux.weixin.qq.com/)
