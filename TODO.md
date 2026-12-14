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


### S. 安全与性能加固轮(2026-12-10,基于两路审计 + 逐条动态复现)

**先说结论:审计里的"严重"项全部经动态验证成立,且修复过程中又暴露出两个我自己的实现缺陷。**

#### 已验证并修复
- [x] **S1 无鉴权 + 绑 0.0.0.0**:此前局域网任意设备可读全部简历/改 AI 配置/操控隔离浏览器/`confirm=DELETE` 清库
  → 新增 `security/gate.py`:回环免登录、非回环必须持令牌(浏览器走 `/gate` 一次性换 HttpOnly+SameSite=Strict Cookie,程序化用 `X-JobPilot-Token`);写操作校验 Origin;`next` 只允许站内跳转(防开放重定向);令牌启动即生成,仅本机可反查
  → 实测 20 项全通过:局域网读数据 401、删库 401、页面导航 302 到令牌门、错误令牌 401、Cookie 属性正确、跨源写 403、本机体验不变
- [x] **S2 改 base_url 可外带已存 API Key**:留空 api_key 会沿用旧 Key 发往新地址
  → 端点变更即作废旧 Key,必须重新输入;远程地址强制 https;本机推理服务(ollama 等)显式放开回环(此前被 SSRF 规则一并挡掉,根本配不了)
- [x] **S3 `Runtime.evaluate` 模板可注入任意 JS**:`_build_eval` 顺序 `str.replace`,selector 里放 `__TEXT__` 即可改写已转义的字符串
  → 改为**单次扫描替换**(`re.sub` + 回调),并拒绝参数中出现占位符、统一长度上限;实测注入被拒、正常参数与恶意字面量均按字符串处理
- [x] **H4 SSRF 可被数字写法绕过**:`2130706433` / `127.1` / `0x7f000001` / `0177.0.0.1` 此前全部放行
  → 还原十进制/十六进制/八进制/短写为标准 IP 后判定;域名做 DNS 解析并校验**全部** A/AAAA(阻断 rebinding);解析失败按拒绝处理;补常见 metadata 域名
- [x] **H1 简历列表返回手机号/邮箱明文**(此前只是"旁边加个 masked 字段")→ 列表替换为遮蔽值,新增按需取明文端点(可审计),前端"修正"改为先取明文
- [x] **新发现 IDOR**:`PATCH /resumes/{id}/versions/{vid}` 传了 resume_id 却从不校验归属,任何客户端猜到 version_id 就能改 → 改为 JOIN resumes 校验 user_id + 版本匹配 + 字段白名单
- [x] **H2 删除动作自毁审计** → 删除**前**先写 begin 记录;新增 `data/audit/audit-YYYYMM.jsonl` 追加式台账(表被清空后证据仍在);删除后立即重建默认用户并刷新 `app.state`(此前要等重启才恢复,期间所有写入外键失败)
- [x] **M8 审计 detail 被算出来又丢弃** → 加 `detail` 列并落库;台账写失败/列缺失均降级告警,**绝不让审计把业务请求打成 500**
- [x] **M5 `raise JSONResponse` 导致 500**(缺 confirm 的删除)→ 改 return;实测 400 + 可机读错误码
- [x] **M6 用户输入在 try 外做 int()**(`pages:"abc"` → 500)→ 类型与范围校验,400
- [x] **M7 里程碑 PATCH 写不存在的 notes 列** → 移出白名单
- [x] **原生 prompt 弹窗残留**(简历字段修正)→ 改应用内弹窗,并顺带修掉 URL 里写死的 `/resumes/x/`
- [x] **SSE 广播是死代码**(`_broadcast` 定义了从未被调用,通道只会发心跳)→ 服务层加监听器注册表(避免反向 import 造成循环),通知写入后真正广播
- [x] **同步抓取阻塞整个事件循环**(async 端点里同步 httpx + `time.sleep`,同步期间 SSE/画面/其他 API 全停)→ 改 `run_in_threadpool`
- [x] **热路径索引缺口** → 新增 `idx_market_obs_persona`、`idx_matches_profile_job`、`idx_jobs_active_seen`(部分索引)、`idx_facts_user_type`、`idx_tasks_lease`、`idx_tasks_pending`
- [x] **城市筛选在 location_json 上整段 LIKE**(无法用索引)→ 加 `city` STORED 生成列 + 索引,筛选改走该列
- [x] **通知写入失败静默 return None** → 至少 warning 留痕

#### 修复过程中暴露并解决的两个自身缺陷(诚实记录)
1. `_append_journal` 读 `record['created_at']` 而我写的键是 `ts` → KeyError,不仅台账没生成,还把带审计的业务请求打成 500
2. 用 `PRAGMA table_info` 判断生成列是否存在 —— **该视图不返回生成列**,导致每次启动重复 ALTER → `duplicate column name: city` → **VM 服务崩溃循环 39 次**;本地因隔离测试每次用全新库而没暴露
   → 改用 `table_xinfo` 并对 duplicate 幂等;实测同一数据目录连续启动 3 次全部正常,VM 重启后新日志 0 报错

#### 更正一条审计/自查中的错误结论
- `candidate_skills(user_id, skill_id)` **并非缺索引** —— 表上有 `UNIQUE(user_id, skill_id)`,已隐含索引。我早前的索引核查脚本只看 `sqlite_master` 里的具名索引,漏了约束隐含索引,结论有误。

#### 仍未做(下一轮)
- [ ] market_service 的 N+1 与 Python 侧聚合下推(观察行 × 技能表双层循环,1k 样本约 2000 次查询 → 目标 3~4 次)
- [ ] match_service 同一岗位 JSON 字段被 `json.loads` 2~3 次;匹配循环内逐岗去重查询
- [ ] worker 并发度=1、固定 30s 退避、租约仅启动时回收;`background_tasks`/`task_events` 无界增长;`retention_until` 字段定义了无人使用
- [ ] 备份未实现(`BACKUPS_DIR` 建了但无代码);无 schema 版本表/迁移运行器
- [ ] 上传:先整包读入内存再校验大小、MIME 校验因传 None 而失效、PDF/DOCX 解压无上限(zip bomb)
- [ ] SQLite `database is locked` 无重试;SSE 无每用户连接上限;`uid` 为空时共享队列
- [ ] 前端整块 innerHTML 重渲染、30+ 处 api→toast→render 三连、枚举标签前后端各一份
- [ ] 把 6 套断言脚本从工作区移**进仓库**并接 CI(仓库内现存的 `_smoke1.py` 只有 14 行、0 断言)
- [ ] FTS5:要么真正建 `jobs_fts` 用于关键词检索,要么从自检里去掉,别报告一个没在用的能力
- [ ] 设置页增加"访问控制"面板(本机查看/轮换令牌、查看当前来源是否被挡)


### T. 书签采集"没法用"的真实原因与端到端修复(2026-12-10)

**先承认流程问题**:此前我只验证了服务端(采集端点、桥页可达、门禁不误伤),
**从未在真实浏览器里装过书签、点过一次** —— 你报的"点书签没反应"正好落在我验证的空白区。
本轮补上忠实测试(真实鼠标事件产生用户激活 → 执行书签 → 检查新窗口 → 检查落库)。

**测出来的根因(与猜测不同)**:我把顺序写成了 `confirm()` → `window.open()`。
Chrome 的瞬时用户激活(transient activation)会被模态框消耗,激活过期后
`window.open` 落进弹窗拦截器 —— 于是书签点了像没反应。

实测证据:
```
真实点击激活下: window.open 结果 = 窗口对象;标签页出现 http://…/capture-inbox
confirm 之后再开: 弹窗被拦,只剩一句 alert
```

**已修复**
- [x] 书签改为**先开桥页再做任何弹窗**;`alert/confirm` 从平台页面里彻底移除
- [x] 确认与预览环节整体搬到桥页:桥页调 `/capture/preview` 展示可编辑字段,用户核对后点"确认入库"
      (比原来更安全:用户在提交前能看到将要写入的内容)
- [x] 桥页 `save()` 空引用 bug:降级路径没有 `bSave` 按钮导致
      `TypeError: Cannot set properties of null (setting 'disabled')`,采集静默失败
      → 改为防御性取字段;降级路径也提供"正文 + 确认声明 + 确认入库"的完整 UI
- [x] `/api/v1/capture/preview` 纳入门禁公开例外:它是纯解析、需采集令牌、不写库、只回显调用方自己提交的内容;
      此前桥页未带会话 Cookie 时 401 → 触发降级 → 撞上上面的空引用
- [x] 书签体积从 4950 → 3714 字符(逻辑简化)
- [x] 正文过短时的提示改为可操作文案(指出要点"岗位详情页",城市列表页内容不完整)

**测试自身的两处缺陷(也修了,避免假失败)**
- `_test_bm_e2e.py` 断言只认"新增 id",而去重更新返回 `updated` 同样成功 → 改为按公司+岗位定位
- `_smoke_v13.py` / `_verify_capture.py` 在非空库上断言 `created/captured` → 改为接受 `skipped/updated`(幂等)

**端到端验证结果(VM,真实用户激活)**
```
监听执行: true | window.open: OK | 弹窗/异常记录: []
桥页标签: [http://192.168.66.130:8000/capture-inbox]
桥页标题: 确认入库前请核对
字段: 岗位=… 公司=云帆算通科技有限公司 城市=深圳市 薪资=25-35K/月 类型=white_collar
确认后: 已采集入库 | 匹配=已排队
入库校验: 渠道 bookmarklet | host 记录正确
结论: 书签采集端到端可用
```
- 本地七套全通过;VM 五套(经门禁)全通过;`_test_bm_e2e.py` 已纳入统一运行器

**仍需你知道的两点**
1. **书签代码变了,必须重新拖一次**(旧的点了会走已删掉的 confirm 路径)。
   数据连接 → 采集岗位内容 → 「拖拽书签」→ 先 `Ctrl+Shift+B` 显示书签栏 → 把按钮**拖**过去
2. 弹窗权限:若浏览器全局禁弹窗,`zhipin.com/zhaopin.com/yupao.com` 需允许弹出窗口;
   被拦时书签会明确提示改用「采集器」(粘贴路径不依赖任何弹窗)


### U. BOSS 封锁事件与限速治理(2026-12-11)

**发生了什么**:开发期测试(约 40 分钟内 10+ 次真实站点访问:探测×2/诊断/采集×2/自动采集×2,
每次含导航+滚动+多次接口触发)导致 BOSS 对出口 IP 返回封锁页"访问受限…暂时被限制访问",
持续约 2 小时。这是**我的设计缺陷**:回归脚本默认就打真实站点。

**归因(诚实记录)**
1. 无头浏览器指纹仍可识别:UA 已修,但 navigator.webdriver、CDP 运行时痕迹、无鼠标轨迹等仍在
2. 未登录高频访问比登录态更可疑
3. IP 级封锁:VM 经 NAT 与家里设备共用公网出口,封锁影响同一出口的所有访问

**已实施(全部在"少打扰"边界内,不做任何反检测/绕过)**
- [x] 新增 `browser/collect_policy.py`:命中封锁/风控信号 → 持久化到 `data/collect_block.json`
      (含恢复时间);恢复前拒绝对该平台开启采集会话(451 PLATFORM_BLOCKED + 剩余分钟数)
- [x] 封锁信号识别:封锁页文本("访问受限/暂时被限制访问/异常行为")与接口 code 31/37
- [x] 限速收紧:滚动间隔 2.2s → 4.5s;滚动轮数默认 3 → 2,上限 8 → 6
- [x] 镜像空闲帧率 320ms → 500ms(拖动保持 110ms,交互体验优先)
- [x] 测试脚本加守卫开关:默认跳过真实站点访问,需 `BOSS_LIVE=1` 显式启用
      (e2e 书签测试走 example.com,不受开关影响)
- [x] `collect/state` 返回当前封锁状态(原因 + 剩余分钟)

**验证**:collect_policy 单元测试 9 项全过(记录/生效拒绝/文本识别/过期清理/持久化);
守卫实测:无开关时脚本输出"跳过"且零请求;九套回归全通过(含新增策略测试)。

**遗留**
- [ ] "更多"浮层的移动端复测(HTML/CSS/JS 已就位,未截图确认)
- [ ] 登录后采集的薪资验证(需要用户本人登录,等待用户操作)


## V. 下一批待做（用户 2026-12-14 明确排序，按序交付）

前置：用户已在设置页填 AI 配置（需先确认「测试连接」结果）。

1. **AI 分割（两处）**
   - 共用核心 `ai_split(text, kind)`，kind = `jobs` | `resume_experience`
   - 硬约束：只切分归类，不补写/改写/推测；每个字段须能在原文找到；后端二次校验，
     未在原文出现的值标低置信
   - 岗位侧出口：采集预览表格 → 逐条编辑/丢弃 → 确认才入库（`capture_client=ai_split`）
   - 简历侧出口：简历详情 → AI 分割经历 → 确认写回结构化 experience 条目，
     替换现有 `split_roles` 结果但保留其作对照
2. **AI 参与匹配**（当前匹配全程无 AI：硬过滤 + 词表加权打分）
   - 输入：画像（技能+经历+证书）× 岗位（标题+描述+要求）
   - 输出每维度：命中/部分命中/缺失、依据来自简历哪一句、可迁移判断、缺什么怎么补
   - 加一句人话解释分数来源
   - 算术分保留为打底，AI 语义判断覆盖，两者在界面上分别标注来源
3. **兜底标注（不可让步）**
   - 未配 Key：走规则兜底，界面明确写「规则匹配」；配了且成功：写「AI 匹配」
   - 禁止把规则结果标成 AI 结果
4. **主页式简历展示**
   - 像个人主页那样呈现简历：姓名/意向/技能标签/经历时间线/项目/证书/教育
   - 数据来源：resume 解析字段 + 已确认事实；未确认项标注状态，不隐藏也不冒充
   - 取代当前"字段表格"式展示
5. **用真实简历验证**：`李泽基-简历-AI_Agent开发与FDE方向.docx`
   - 经历分段是否切对（当前正则切 10 段，AI 应更准）
   - 匹配是否识别出同义技能（如"精通 K8s" ↔ "熟悉容器编排 Docker/Kubernetes"）
6. **回归 + 部署 + 提交**：九套全过 → VM 部署 → 数据清零 → push

待用户回答：**当前展示具体哪里不行**（岗位列表卡片信息太薄 / 匹配详情页看不懂 / 分割预览表格）。

**已确认（2026-12-14）：三处都要改**

7. **岗位列表卡片太薄** → 卡片需直接可读：岗位名、公司、城市、薪资、
   匹配分与分差来源（命中/缺失哪几维）、来源渠道标签、发布时间；
   不点详情也能判断要不要看
8. **匹配详情页看不懂** → 重做信息层级：先给结论（多少分、为什么、缺什么），
   再给逐维度依据（每条指向简历原句），最后才是原始字段；
   规则分与 AI 分分别标注来源
9. **分割预览表格** → AI 分割结果必须可逐条编辑/丢弃/全部确认，
   每行带原文证据入口；未确认不落库

接手方式：新会话直接说「按 TODO V 节做」。前置是 AI 配置已填且测试连接通过
（2026-12-14 实测本机 configured=None、base_url 与 model 均空，测试连接返回
400「请先填写 API 地址与模型名」——尚未配置）。

## W. 产品收口：自动分析 + 可视化（用户 2026-12-14 指定）

**方向**：删掉「AI Agent」独立菜单页。数据采集进来后，在已配置 AI 的情况下
**自动跑完整条分析链**，用户不需要逐个点按钮。

### 1. 移除 AI Agent 菜单入口
- 侧边栏去掉该项；后端 agent 能力（意图→计划→审批→执行）保留，
  但不再作为独立页面暴露，改为在分析页里按需触发
- 同步清理 `TOOL_LABELS` 之外的死链与空态文案

### 2. 采集后自动分析（无人工触发）
触发点：`/capture`、`/capture/api`、`/jobs/import`、同步公开岗位 之后
自动入队（复用 background_tasks 队列，不阻塞请求）：

```
画像缺失 → 从简历自动建画像（已有 draft_from_resume）
   ↓
新岗位 → 批量匹配（match_batch，已有）
   ↓
Top N 岗位 → 差距分析（gap_analyze）
   ↓
市场聚合（market_service：薪资分布/技能频次/城市热度）
   ↓
AI 已配置 → 为每个结论生成一句人话解读；未配置 → 只出图表并标注「规则统计」
```

进度与结果通过现有 SSE 推送，分析页显示"正在分析 / 已完成 / 用了哪条引擎"。

### 3. 分析页可视化（用已有表，不新造数据）
| 图 | 数据源 | 说明 |
|---|---|---|
| 匹配分分布 | job_matches.score | 分箱直方，标出我的 Top 区间 |
| 技能命中 / 缺口 | match 维度 evidence/missing | 横向条形，命中绿、缺口红 |
| 薪资分布 | jobs.salary_json | 按城市分组的箱线/区间条，标注样本数与统计期 |
| 城市 × 岗位热度 | jobs.city 生成列 | 热力表，点击下钻到岗位列表 |
| 岗位新增趋势 | jobs.first_seen_at | 折线，标注同步来源 |
| 来源渠道占比 | capture_client / source_method | 环形或堆叠条，区分插件旁听/粘贴/手工/公开源 |

**硬约束（沿用本项目一贯原则）**：
- 每张图必须显示**样本数、统计周期、数据来源、局限性**；样本不足要明说，不画误导图
- 趋势类结论没有足够样本时不得给出
- AI 解读与规则统计分别标注来源，禁止把规则结果冒充 AI 结果
- 指标一律来自真实入库数据，不得估算或填充

### 4. 验证与交付
- 用真实简历（李泽基 docx）+ 插件旁听整页岗位跑一遍，确认全自动出图
- 九套回归 + 视觉 QA 探针（对比度/命中区/文本裁切/横向溢出/控制台错误）
- 部署 VM、清测试数据、push

## X. 简历管理三项缺口（2026-12-14 实测确认，非猜测）

1. **删除功能根本不存在**
   实测：`main.py` 里没有任何 `DELETE /api/v1/resumes...` 端点，
   `app.js` 里也没有删除按钮/调用。只有 `data.delete_all`（全清，L3 危险操作）
   和 `DELETE /api/v1/resume/facts/{fact_id}`（删单条事实）。
   → 需要：`DELETE /api/v1/resumes/{id}`（级联删 versions/files/关联事实来源），
     带确认弹窗；前端每份简历加删除按钮；删除写审计。
     文件删除需遵守"先校验解析产物归属再删"的既有约束。

2. **上传后不好编辑**
   现状：只有逐字段「修正」弹窗，输入框是**单行 input**。
   经历/技能这类结构化多条目字段用单行框根本没法改（上一轮还出现
   `[object Object]` 被写进库的情况，已在 `8fc8d75` 修掉渲染与预填）。
   → 需要：经历改为条目化编辑（增删改单段，含公司/角色/时间段/描述），
     技能改为标签式增删，长文本用 textarea；编辑后标记"用户已修正"并保留证据链。

3. **主页式简历展示未做**
   当前是字段列表，不是简历视图。见 V 节第 4 项。

## Y. 简历工坊 / 成长计划：半成品收口（2026-12-14 用户指出）

### 简历工坊（workshop）现状与缺口
已有：事实清单、`wfTailor` 选择事实→生成定制草稿（`/resume/tailor-draft`）、草稿列表。
缺：
1. **没有真正的"优化"**：只有按已确认事实**拼装**，不改写、不建议、不针对岗位调整侧重。
   AI 通道（`ai_config_service.chat`）已存在但**无任何调用方**。
2. **依赖链太长才出结果**：上传简历 → 导入事实 → 逐条确认 → 选岗位 → 选事实 → 生成。
   任一环节空着页面就是空的，且空态没告诉用户缺哪一步。
   → 空态需给出**当前卡在哪一步 + 一键补齐**。
3. 草稿生成后**不能编辑**（只能重新生成），没有逐段采纳/拒绝。
4. 没有"这版草稿改了哪里、依据哪条事实"的对照视图。

### 成长计划（growth）现状与缺口
已有：计划列表、里程碑状态（开始/受阻/完成）、手动新建、从差距分析生成、沉淀为事实。
实测：「开始」按钮功能正常（状态确实变为进行中）——之前"没反应"是因为数据被清空后
页面只剩空态。缺：
1. **里程碑不能编辑**：标题/交付物/验收标准/预计投入都建后不可改，
   生成时验收标准写死"待补充"，等于没验收标准。
2. **没有时间维度**：无目标日期、无排序、无逾期提示，"三个月补齐"这类计划无法落地。
3. **"沉淀为事实"没有内容编辑**：直接落库，用户看不到写了什么。
4. 无进度历史（何时开始、卡了多久），统计卡里的"待沉淀证据"与"已完成"是同一个数。
5. 计划无删除/归档入口的确认与后果说明。

### 收口要求
- 两页都要能在**只有简历 + 只有少量岗位**时给出有意义的界面，而不是空白
- 每一步空态都写清"缺什么、去哪补"，并给直达按钮
- AI 相关：未配置时走规则并标注来源；配置后给出可采纳/可拒绝的建议，
  不直接改写用户内容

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

## Z. 2026-12-14 第二批:采集修复 + 去 AI Agent 页 + 分析全自动 + 画像隐形 + 简历主页卡片

### Z1 插件旁听「拦截器共送来 0 个响应」根因与修复
**根因(用脚本做了对照,不是猜的)**:旧正则要求 URL 里出现 `zhipin.com`,
而站点实际用**相对路径** `/wapi/zpgeek/search/joblist.json?page=1` 调接口 → 每一条都被判定不命中。

```
OLD-MISS  NEW-HIT   /wapi/zpgeek/search/joblist.json?page=1&pageSize=30
OLD-MISS  NEW-HIT   /wapi/zpgeek/joblist.json?query=python
OLD-HIT   NEW-HIT   https://www.zhipin.com/wapi/zpgeek/search/joblist.json?page=2
```

- [x] `interceptor.js` 先把 URL 解析成绝对地址,匹配改为只看路径特征
- [x] 新增**钩子心跳**(`kind:"hook"`,立即 + 300ms + 1500ms + 首个响应时各一发)与**中继心跳**
      → 弹窗现在能区分「拦截器没装上」与「装上了但页面没发匹配请求」,上一轮正是卡在无法区分
- [x] 撤回上一轮的错误方向:动态 `chrome.scripting.registerContentScripts` 需要 hosts 授权,
      而插件只申请了 127.0.0.1 → 静默失败。回到 manifest 静态 `content_scripts` + 重载页面
- [x] 弹窗计数改为:钩子状态 / 中继状态 / 看到的响应数 / 命中岗位接口数 / 解析出岗位数
- [x] 新增 `tests/interceptor_test.js`:在 vm 沙箱里**真实加载** interceptor.js,
      模拟 XHR/fetch 相对与绝对路径,10 项断言(修复前必失败)

### Z2 「AI Agent」独立页面移除
- [x] `app.html` 删除导航项与侧栏底部入口
- [x] `app.js` 删除 `renderAgent` / `agentQuick` / `pollAgent` / `decide` / `agentDetail` 整块(约 130 行)
- [x] `NAV_TITLES` / `PAGE_KEYS` / renderers 里的 agent 全部移除
- [x] 后端 `/app/agent` 白名单去掉(直接 404)
- 后端 agent 能力(意图→计划→审批→执行)保留,只是不再作为页面暴露

### Z3 分析全自动(用户不改流程,数据进来就跑完)
- [x] 新增 `services/analysis_service.py`:画像 → 批量匹配 → Top3 差距 → 市场聚合 → 结论解读
      五步都记录 `status/ms/detail`;单步失败不拖垮整条链(状态记 `partial`)
- [x] 新增表 `analysis_runs`、`analysis_insights`
- [x] 触发点(全部入 `background_tasks` 队列,不阻塞请求):
      `/capture/api`(插件)、`/capture`(粘贴)、`/jobs/import`(手动)、`/sources/mohrss/sync`(公开源)
- [x] 新增 `GET /analysis/latest`、`GET /analysis/runs`、`POST /analysis/run`(手动重跑,`force` 绕过去重)
- [x] 工作台用「自动分析」面板替换原 Agent 横幅:链路步骤 + 引擎标注 + 结论解读 + 市场样本数/局限
- [x] 缺省去重:同一分钟内同一触发源只跑一次;连续采集 5 个岗位不会触发 5 条完整分析

### Z4 「画像」隐形(用户:画像这个问题,多余了)
- [x] `analysis_service.ensure_profile()`:没有就从简历建,有就**保守合并**
      (只填补空缺、只做并集,**绝不删除或覆盖用户已有的偏好与约束**)
- [x] `app.js` 的 `openProfileModal` 改为**只读**的「求职档案(来自简历)」视图,
      要改就引导去改简历,而不是在弹窗里重录一遍
- [x] 4 处调用点(工作台引导卡、机会空态、岗位页执行匹配、监测页新建)改为引导上传简历
- [x] 页头画像下拉与「+ 新画像」按钮删除,换成自动分析状态 chip
- [x] 后端三个会 500 的硬点:`monitor-tasks` 不再 `payload["career_profile_id"]` 直取
      (该列 NOT NULL + 外键,不带就 500);`jobs/{id}/match` 与 `match-batch` 改为自动派生
- [x] `/app` 与 `/app/{page}` 不再往模板注入模板根本不用的 profiles(每次渲染少一次查询)
- [x] agent orchestrator 的 `job.match` 也改成自动派生,不再返回"请先创建画像"
- 保留:`career_profiles` 表与两个外键、`match_service` 全部逻辑、`GET/POST/PATCH/DELETE /career-profiles`
  端点(旧前端兼容),只是界面上不再有入口

### Z5 内容质量修复(自动分析测试中暴露出来的真问题)
- [x] `parse_salary_text`:`20-30K` 此前一律落到 `negotiable` → 匹配里"计薪周期不同"把薪资维度打到 0.4,
      解释文案还直接打印出"期望(None)"。现按行业惯例(带 K/万 或金额 ≥1000)默认月薪,并只在识别出金额时才补
- [x] 简历意向:`求职意向：AI Agent 开发 / FDE` 此前不识别(只认"意向岗位")→ 画像名退化成"长沙市 Agent"。
      已补 求职意向/意向方向/求职方向/期望岗位;有意向时不再拼城市前缀
- [x] 技能词典从 **18 条扩到约 100 条**(Docker/Kubernetes/FastAPI/PostgreSQL/Redis/RAG/向量数据库/
      提示词工程/PyTorch/CI-CD/微服务…)。此前简历里的 Docker/K8s/FastAPI 全部"词典未收录",
      差距分析根本算不出来
- [x] 差距分析前自动 `import_skills_from_resume`(此前只有手动点按钮才写 `candidate_skills`,
      导致准备度恒为 0%)
- [x] 准备度**区分两个数**:「有材料证明」与「简历已声明待补证据」。
      此前 0% + "待补 Python" 而 Python 明明写在简历里,看起来像系统没读简历
- [x] `ai_config_service.chat()` 异常分支导入路径写错(`from ..security import sanitize_for_log`,
      而 `security/__init__.py` 是空的)→ AI 调用失败会抛 ImportError 而不是回退规则

### Z6 简历改成「个人主页式」卡片
- [x] `resumeCardHtml()`:姓名/意向 → 城市·学历·期望薪资 → 技能标签 → 按 kind 分组(details)的
      时间线经历(竖轴 + 圆点)→ 证书 → 页脚(解析置信度 / 待确认项 / 遮蔽提示)
- [x] `resumeDetail` 改为「卡片在上、逐字段核对折叠在下」,原有修正入口保留
- [x] 简历列表行改为显示 `意向 · 城市 · 经历 N 段`,不再是"字段:name,skills,..."这种库视图
- [x] `RESUME_FIELD_LABELS` 补 `target_role`

### Z7 本轮验证
- [x] `tests/interceptor_test.js` **10/10**
- [x] `_test_analysis.py` **25/25**(隔离数据目录 + 端口 8101,跑完自删):
      新库无画像 → 上传简历 → 自动建画像(标题=简历意向)、导入岗位 → 自动触发分析、
      五步全 ok、引擎如实标 `rule`、技能自动入库 9 项、词典未收录 0 项、重复导入不产生第二条画像
- [x] `_visual_qa.py` 页面清单去掉 agent,新增简历卡片弹窗扫描
- [ ] VM 部署 + 数据清零 + push

### 仍未做(下一批)
- [ ] **AI 参与匹配**(V.2):AI 目前只用于"结论解读",匹配打分仍是规则;两处结果需分别标注来源
- [ ] 简历条目的**结构化编辑**(X.2):仍是单字段修正,经历不能逐段增删,技能不能标签式增删
- [ ] 简历工坊 / 成长计划的半成品收口(Y)

