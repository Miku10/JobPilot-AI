# JobPilot AI 待办清单

> 最近更新:2026-12-09。UI 参考规范:`dickwu/apple-design-skill`(Apple HIG,按"数字而非形容词"落地对比度与字号)。
> 本文件只保留结论与剩余事项;过程细节见 git 历史。

## 已完成(要点)

### A. 实时画面"点一下就中断"已根治
根因是 SSE 僵尸连接占满 Chrome 同源 6 条连接额度,第 7 次操作起全部超时。
修复:SSE 断开感知 + 客户端 pagehide 主动关闭 + CDP 连接代际与 session 缓存失效 + attach 探活。
键入改 `Input.insertText`(失败回退逐字符),鼠标事件补 `buttons/timestamp`,滚动改真实滚轮事件,画面可选画质。
实测:连续导航 12/12、画面轮询本地 10/10 / VM 15/15、混合负载 10/10。

### B. UI 按 Apple HIG 重做设计系统
token 系统(明暗两套)、对比度实测(正文 16.1:1、次要 6.3:1、三级 4.6:1、强调 5.8:1、ok 5.0:1、warn 5.3:1、danger 6.5:1)、推广页 4 处低对比修正、字号下限、focus-visible 环、reduced-motion/contrast/transparency。
全部页面按原型 DOM 重写(工作台/岗位/监测/Agent/简历/进度/数据连接/设置/市场/竞争力/成长/工坊);签名元素=匹配分仪表 chip + 等宽数字。
原生弹窗 `prompt/confirm` 全部替换为模态框;深链 `/app/jobs` 等直达;UTC 存储→本地展示;渲染异常兜底不白屏。
修复两处运行时崩溃(监测缺 `newMonitor`、Agent 读 `goal` 应为 `goal_text`)。

### C. 输入框彻底去原生
根因:CSS 属性选择器不匹配默认值,没写 `type` 的 `<input>` 不被 `[type="text"]` 命中。
改排除式选择器 + 给 31 个裸 input 补 `type="text"`;checkbox/radio 全自绘;number 去微调按钮;file 虚线化;新增 toggle 组件;勾选行统一 `.checkline`(命中区 ≥28px)。

### D. 真实数据通道
中国公共招聘网公开列表同步(真实数据、字段映射、来源与授权依据、页间 1.5s 限速、按 source_record_id 幂等),同步后自动触发匹配;VM 实测导入 33 条真实岗位。
`demo_seed` 来源与历史演示岗位启动即清理;界面不再出现"演示数据/数据保存在本机"标记。

### E. 风控/验证页"不断刷新要校验"
原则:不破解、不绕过验证码与风控(docs03;反不正当竞争法第 13 条)。
`browser/guard.py` 识别验证页 → 自动动作返回 425 并暂停;**用户在画面中的点击/输入/滚动不拦截**(完成验证正需要它);"我已完成验证"按页面指纹放行,换新验证页再暂停;同站导航最小间隔 + 失败指数退避(429);动作加入人类节奏;界面显示暂停站点与恢复入口。

### F. 内容自动带出,用户只确认/修改
`GET /career-profiles/draft`(职业类型/技能/城市/薪资/证书/经历/学历由简历解析带出 + 字段置信度 + 待确认标记)、`GET /resume/suggestions`(建议词)、`POST /career/skills/import-from-resume`、`POST /resume/facts/import-from-resume`(状态一律待核验,确认后才能进草稿)。画像弹窗改为"确认并保存"预填。

### G. 浏览器书签采集(智联/BOSS/鱼泡)
主机名→数据源识别;字段提取复用手动导入规则(不依赖站点私有 DOM);幂等去重;采集即匹配;`capture_channel`/`capture_host` 落库(ADD COLUMN 迁移)。
安全:本机令牌 + `secrets.compare_digest`、`attested` 必真、正文≤20000 字符、请求体≤400KB、SSRF 校验、多余字段丢弃、`credentials:'omit'`、CORS `*`。
提取修正:城市不再误判"南山市";公司名裁掉融资/规模尾巴;薪资补计薪周期(`25-35K`→`25-35K/月`)。

### H. 采集器(免安装主路径)
`POST /capture/preview` 解析预览不入库 → 字段逐条可编辑 → `POST /capture`(channel=paste)确认入库;未识别字段明确提示"建议补填"。

### I. 复制失败的根因与降级
`http://IP:端口` 是非安全上下文:`navigator.clipboard` 不存在、`execCommand('copy')` 返回 false。
`copyTextSmart()` 三层降级(Clipboard API → execCommand → 弹窗可选全文,从 `javascript:` 开头显示);记录 `__lastCopyMethod`;非安全上下文时卡片顶部预先提示并给免复制出路。

### J. 书签在 https 站点必然失败 → 采集桥页
实测(A/B 对照,同一 POST 从不同页面发起):

| 发起页面 | → `http://127.0.0.1:8000` | → `http://192.168.66.130:8000` |
|---|---|---|
| `https://…`(等价 zhipin/智联) | **BLOCKED** | **BLOCKED** |
| `http://…/app/sources`(应用自身) | 可达(401) | 可达(401) |

Chrome 禁止 https 页面向任何 `http://` 地址发 fetch,**连 127.0.0.1 也拦**;故"端口转发到 127.0.0.1"的建议作废。
解决:利用**顶层导航不受混合内容限制**,新增 `GET /capture-inbox` 桥页,书签在 https 页时改走 `window.open` + `postMessage`(正文不进 URL、不进服务日志、不进浏览器历史);就绪握手 + ping 重发消除竞态;targetOrigin 固定为服务地址;弹窗被拦或 8s 无响应则提示改用采集器。
端到端实测:桥页显示"已采集入库",字段 `算法工程师 / 鲲鹏智能科技有限公司 / 深圳市 / 30-45K/月`,渠道 `bookmarklet`,host `zhipin.com`,来源识别 BOSS直聘。

### K. 测试数据治理
`/data/delete-all` 覆盖全部 V1.3 业务表并清附件(保留数据源目录、技能词典、AI 配置);冒烟改到隔离数据目录 + 独立端口 8100,跑完自删(`_smoke_isolated.py` 现含 4 套);`_reset_all.py` 一键清本地 + VM。
当前状态:本地与 VM 均为岗位 0 / 画像 0 / 事实 0 / 计划 0。

### L. 降低上手成本(2026-12-09,用户反馈"上手成本还是太高")
把主路径压缩成**两步:复制 → 粘贴**,书签降为可选进阶。
- [x] **全局 Ctrl+V 采集**:在应用任意页面粘贴,若内容像岗位页(关键词命中 ≥3)自动弹出采集窗;粘贴到输入框时不抢事件;普通文本不打扰
- [x] 采集弹窗内也可直接 Ctrl+V,粘贴即解析;字段可逐条修改后确认入库
- [x] 岗位发现页顶部按钮重排为:`粘贴采集岗位`(主) / `同步公开岗位` / `手动填写` / `执行匹配`,并提示"回本页按 Ctrl+V 也可直接采集"
- [x] 岗位库为空时给引导块(同步公开岗位 / 粘贴一个岗位),不再是一句"试试手动导入"
- [x] 区分"库为空"与"筛选没命中",后者给"清除筛选条件"按钮
- [x] 工作台空状态同样给三个动作按钮 + Ctrl+V 提示(用户落地即见)
- [x] 采集卡片顶部加"最省事的用法"一句话说明;标题从"浏览器书签采集"改为"采集岗位内容"
- [x] 抽出可复用组件 `mountCaptureEditor({box,text,url,token,channel,pre,onDone})`,采集器与粘贴弹窗共用同一套识别/编辑/入库逻辑
- [x] `window.syncPublicJobs()` 一键同步(默认 2 页 ≈ 40 条官方公开岗位),按钮态与失败回滚
- [x] 新增 `_verify_ux.py` 并纳入 `_smoke_isolated.py`(现 5 套):校验按钮存在、空状态引导、`looksLikeJobPage` 判定、粘贴弹窗识别字段与入库渠道
- [x] 实测:粘贴弹窗识别 `后端开发工程师 / 南方云算科技有限公司 / 深圳市 / 22-32K/月`,入库渠道 `paste`;`looksLikeJobPage` 对普通文本返回 False(不误弹)


### Q. CDP 滑动验证拖不动(2026-12-09)
**根因(已用对照组证明)**:`Input.dispatchMouseEvent` 的 `mouseMoved` 事件此前**不存在**,
且 `buttons` 位掩码只在 `mousePressed` 时给 1、移动时给 0 → 页面认为鼠标已松开,拖动必然无效。
多数滑块/验证码实现会在 move 事件里校验 `e.buttons === 1`,所以这类控件完全拖不动。

**修复**
- [x] `mouse_event()` 支持 `mouseMoved`,并新增 `held` 参数:`buttons`/`button` 与按下状态一致
- [x] 新增 `pointer_event(phase=down/move/up)`:单事件中继,连接时重置按下状态(不继承脏状态)
- [x] 新增 `drag(x1,y1 → x2,y2, steps, hold_ms)`:按下 → 按住逐步移动 → 松开
- [x] API:`POST /browser/screen/pointer`(实时拖动用)、`POST /browser/screen/drag`(一次完整拖动)
- [x] 画面镜像改为**指针中继**:pointerdown/move/up 直接转发;移动事件"只发最新位置"避免慢网络下堆积
- [x] 帧率自适应:空闲 900ms,指针按下期间 220ms(拖滑块必须有即时反馈,否则视觉上像没反应)
- [x] 界面说明边界:只做忠实中继,**不识别缺口、不生成拟人轨迹、不自动重试验证** —— 滑动验证由用户本人完成
- [x] 新增 `_verify_drag.py` 并纳入隔离运行器(现 6 套):严格滑块(要求 buttons===1)可拖、指针中继可拖、**对照组 buttons=0 时拖不动**(复现旧行为,证明根因)
- [x] 本地与 VM 端点实测:pointer down/move/up 与 drag 均 200,动作日志记录 `screen.drag`/`screen.pointer.*`

**诚实预期**:即便拖动通了,BOSS/智联这类站点的风控仍可能因无头/CDP 特征拒绝通过。
真正稳的路径仍是「复制 → Ctrl+V 粘贴采集」或「同步公开岗位」。


### R. CDP 启动超时(2026-12-09,用户反馈"cdp启动超时了")
**根因(取证确认)**:上一会话的 chromium 成为**孤儿进程**仍占着 `SingletonLock`:

```
SingletonLock -> miku-virtual-machine-1270086     ← 锁指向仍存活的 PID
1270086 /usr/lib/chromium/chromium --user-data-dir=.../isolated-default --headless=new ...
```

此后每次 `/browser/start`:新进程发现存活单例 → 把请求移交给它 → **自己立即退出** →
不生成 `DevToolsActivePort` → 等待 25 秒 → `504 等待本机浏览器 CDP 端点超时(启动器已退出)`。

两个代码缺陷叠加导致:
1. `stop()` 只对我们跟踪的 Popen PID 发 terminate。Linux 上 `/usr/lib/chromium/chromium` 是**包装脚本**,
   会 fork 出真实浏览器进程(与 Windows chrome.exe 交接同类问题),因此真实进程留下孤儿。
2. `DevToolsActivePort` 在 **Popen 之后**才删除。存活实例早先写过该文件,我们删掉后它不会重写,
   于是新会话永远等不到端口文件。

**修复**
- [x] 新增 `_iter_profile_pids()`:按命令行中的 profile 目录找进程(**不依赖跟踪句柄**),排除自身与查询命令自匹配
- [x] 新增 `_reap_profile()`:先 SIGTERM,超时再 SIGKILL;Windows 额外 `taskkill /F /T` 清进程树
- [x] 新增 `_clear_singleton_files()`:仅在确认无存活实例后清理 `SingletonLock/Cookie/Socket`
- [x] `start()` 启动前清扫孤儿 + 清锁,并把端口文件删除**移到 Popen 之前**
- [x] `start()` 等待失败时**自愈重试一次**(清扫后重启);仍失败给出可诊断错误(是否仍有进程占用 / 二进制是否可运行)
- [x] `stop()` 收尾按 profile 清扫并释放锁,不再只依赖 Popen 句柄
- [x] 启动等待默认 25s → 35s,可用 `JOBPILOT_BROWSER_START_TIMEOUT` 调整(VM 冷启动在内存压力下偏慢)

**验证(VM 忠实复现:强杀应用跳过优雅关闭以制造孤儿)**

| 步骤 | 修复前 | 修复后 |
|---|---|---|
| 制造孤儿后再 start | `504`,25.2s | `200`,**1.1s** |
| 应用日志 | 无自愈 | `已清理 2 个仍占用该 profile 的残留浏览器进程` |
| 连续 3 轮 start/stop | 进程堆积(曾见 15 个) | 每轮 0.1-1.2s,停止后**真实浏览器进程 0 个** |
| 单例锁 | 残留 | `(已清理,无锁)` |

六套回归(含拖动、采集、UX)在本地与 VM 均通过。


## 待做

### M. AI 接入(代码就绪,等真实 Key)
- [ ] 把已配置 LLM 真正接进:简历解析增强、匹配解释文案、Agent 意图解析、市场报告草稿(`ai_config_service.chat()` 已实现,调用方仍是规则引擎)
- [ ] 无 Key / 调用失败时明确回退并在界面标注"当前为规则结果"
- [ ] 模型输出 schema 校验与证据绑定(禁止无来源数字)

### N. 采集链路继续增强
- [ ] 桥页投递后自动回跳原标签页,减少一次手动切换
- [ ] 列表页支持"采集本页多个岗位"(逐条确认,不批量入库)
- [ ] 岗位字段提取的置信度可视化,低置信字段在 UI 高亮待确认
- [ ] 采集来源许可状态管理:平台书面许可通过/否决后,能一键停用对应来源采集

### O. 实时画面增强(备选路径)
- [ ] 帧推送改 WebSocket/SSE,点击后本地即时回显光标动画(当前 0.8s 轮询)
- [ ] 变化区域增量截图或 `video` 抓帧降带宽
- [ ] 画面上选择器拾取(点击回填 CSS selector)
- [ ] 双击/右键/拖拽等事件补齐

### P. 视觉与工程
- [ ] 图标仍是字符占位(`⌕ ◷ ✧ ⌁`),替换为原型 `iconSvg()` SVG 图标集
- [ ] 移动端(≤760px)逐页走查
- [ ] 冒烟纳入 CI(本地起服务 + 全量断言)
- [ ] `market_observations` 与授权撤回联动清理(来源撤销→按保留策略删除样本)
- [ ] 数据库 + 附件一致性备份任务(SQLite online backup API)
- [ ] 平台连接器:仍处"等待书面许可",未启用自动读取

## 部署现状备忘

- 代码:https://github.com/Miku10/JobPilot-AI(main)
- VM:192.168.66.130,systemd 用户服务 `jobpilot`(Linger=yes),`--host 0.0.0.0 --port 8000 --workers 1`;重启 `systemctl --user restart jobpilot`,日志 `journalctl --user -u jobpilot -n 50`
- 采集入口:书签端点随访问地址动态生成(VM 上为 `http://192.168.66.130:8000/api/v1/capture`);桥页 `/capture-inbox`
- 已知:整体重置数据目录会重置采集令牌 `data/capture_token`,旧书签返回 401 → 重新拖书签或改用采集器(不需要令牌)
- 本机 Chromium:VM `/usr/bin/chromium`(无头);80 端口服务已按用户要求停止并禁用
- 工程脚本(仓库外):部署 `_deploy_vm.py`;测试 `_smoke_isolated.py`(4 套)或单独 `_smoke_api.py`/`_smoke_v13.py`/`_verify_capture.py`/`_verify_collector.py`(env `JP_BASE`/`JP_HOST`);页面自审 `_shoot3.py`/`_ui_shots.py`/`_shot_capui.py`(直连 CDP,不受 SSRF 限制);清理 `_reset_all.py`
- 验证记录:本地四套全绿;VM 四套全绿;桥页端到端入库通过
