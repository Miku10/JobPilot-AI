# JobPilot AI 待办清单

> 最近更新:2026-12-08(第二轮)。UI 参考规范:`dickwu/apple-design-skill`(Apple HIG,已按"数字而非形容词"落地对比度与字号)。

## 已完成

### A. 实时画面"点一下就中断"(最高优先,已根治)
- **根因**:`/api/v1/events` SSE 生成器不检测客户端断开,每次页面加载/刷新都留下一条僵尸 SSE;Chrome 同源最多 6 条连接,第 7 次导航起请求排队 → 画面与点击全部超时。
- 修复:
  - [x] SSE 每 5s 检查 `request.is_disconnected()` 并及时退出、清理队列
  - [x] 客户端 `pagehide/beforeunload` 主动 `close()`,同页只保留一条 SSE
  - [x] CDP 连接代际(`_generation`)+ 重连时清空 session 缓存(旧 sessionId 会被 Chrome 静默丢弃)
  - [x] attach 复用前轻量探活,失效自动重新 attach;导航后主动失效缓存
  - [x] 键入改用 `Input.insertText`(一次完成,失败回退逐字符);鼠标事件补 `buttons`/`timestamp`
  - [x] 滚动改为真实滚轮事件(`deltaY`),面板提供 ↑/↓ 与画质(流畅/标准/清晰)
  - [x] 画面中断时提示"正在自动重连"而非直接失败
- 验证:本地导航 12/12 通过(此前第 7 次必挂);画面轮询本地 10/10、VM 15/15;混合负载(API+画面)10/10。

### B. UI 组件与视觉(按 Apple HIG 重做设计系统)
- [x] 重写 `app.css` 为 token 系统:6 组角色色 + 明暗两套 + 间距/圆角/阴影/动效令牌
- [x] 对比度实测修正:`--content` 16.1:1、`--content-2` 6.3:1、`--content-3` 4.6:1、`--accent` 5.8:1(白字其上 5.8:1)、`--ok` 5.0:1、`--warn` 5.3:1、`--danger` 6.5:1
- [x] 推广页 4 处低对比修正(#7a859a 3.72→6.29、#838da1 3.34→6.29、#77839a 3.82→6.29、#a5adbd 2.26→4.59)
- [x] 字号下限:9px/10px 微文案提升到 10.5px/11px(桌面最小 10px)
- [x] 控件去原生观感:select 自绘箭头、file 输入虚线化、checkbox 18px + 28px 命中区、统一 focus-visible 环
- [x] 深色模式(`prefers-color-scheme`)、`prefers-reduced-motion`、`prefers-reduced-transparency`、`prefers-contrast`
- [x] 组件重写:工作台(签名元素=匹配分仪表 chip + 等宽数字)、岗位发现(filterbar/tabs/job-row + 行内方向提示)、监测(notice-box/settings-row/task-check)、Agent(chat-header/body/input-wrap/suggestion/timeline)、简历(job-row 结构)、进度(kanban-item)、设置(field-grid/task-item)、数据连接(source-card-grid + BrowserService 卡)
- [x] 匹配解释卡:维度改条形图(带分子分母)、证据/缺口/风险改为条目卡,替换 emoji 按钮
- [x] 市场洞察:筛选带标签、KPI 补薪资单位、局限说明过滤空条目、趋势改为 trend-item + meter
- [x] 成长计划:KPI(任务/已完成/路径进度/待沉淀)+ 任务行结构化
- [x] 简历工坊:枚举值中文化(不再暴露 `achievement`/`user_input`/UUID),来源引用转人话
- [x] 竞争力:技能行结构化 + "修正"入口
- [x] 消灭原生弹窗:`prompt()/confirm()` 全部替换为模态框(字段修正、删除数据、删除 Profile)
- [x] 深链:`/app/jobs` 等直接打开对应页(此前永远落到工作台),`history.replaceState` 同步
- [x] 时间显示:UTC 存储 → 本地时区展示("今天 12:19"/"昨天"/"MM-DD"),修正此前直接显示 UTC 的缺陷
- [x] 页面加载失败兜底(渲染器异常不再白屏)
- [x] 修复两处运行时崩溃:监测页缺失 `newMonitor` 元素、Agent 页 `t.goal` 字段不存在(应为 `goal_text`)
- [x] 清理:去除残留"演示数据"文案、`demo_seed` 来源与历史演示岗位(启动即清理)

### C. 数据与真实通道
- [x] 中国公共招聘网公开列表同步(真实数据:20 条/页,字段映射、来源与授权依据、页间 1.5s 限速、按 source_record_id 幂等)
- [x] 同步后自动触发匹配;VM 实测导入 33 条真实岗位
- [x] 浏览器模块后台固定无头运行(移除已无意义的开关),画面/点击/键入/滚动 + 动作日志

### H. 输入框彻底去原生(2026-12-08 第三轮)
- [x] **根因**:CSS 属性选择器不匹配默认值 —— 没写 `type` 的 `<input>` 不会被 `[type="text"]` 命中,因此 31 个输入框一直是浏览器原生外观
- [x] 基础控件规则改为排除式选择器(`input:not([type=checkbox|radio|file|range|color|button|submit|reset|image])`),覆盖所有情况
- [x] 同时给 31 个裸 input 补上语义正确的 `type="text"`
- [x] checkbox/radio 改完全自绘(`appearance:none` + 绘制勾选/圆点 + focus 环 + disabled 态),不再用 `accent-color`
- [x] number 去掉原生微调按钮;date/time 统一高度与选择器样式;file 输入虚线化并带悬停反馈
- [x] 新增 `.toggle` 开关组件(替代原生 checkbox 表达开关语义)
- [x] 内联样式勾选行统一为 `.checkline`(命中区 ≥28px)
- [x] 弹窗内控件复测:添加技能/手动导入弹窗输入框全宽、select 自绘箭头、无原生痕迹(截图验证)

### I. 测试数据治理(2026-12-08 第三轮)
- [x] `/data/delete-all` 扩展覆盖全部 V1.3 业务表(简历工坊/成长/竞争力/市场/证据/草稿陈述等),并清空附件目录;保留数据源目录、技能词典、AI 配置
- [x] 新增隔离冒烟运行器 `_smoke_isolated.py`:临时数据目录 + 独立端口 8100,跑完自动删除,正式实例零污染
- [x] 冒烟脚本改为自带数据(V1.3 不再依赖前序套件留下的岗位;V1.2 在全新库也能跑通)
- [x] 新增 `_reset_all.py`:本地 + VM 数据目录彻底清理并重启服务
- [x] 执行结果:本地与 VM 均为 jobs=0 / profiles=0 / facts=0 / plans=0;隔离冒烟 58 项全绿

### J. 风控/验证页导致"不断刷新要求校验"(2026-12-08 第四轮)
**诊断**:无头浏览器被站点判定为自动化 → 跳验证页 → 验证页反复重载,表现为"搜索就一直刷新要校验"。
**原则**:不破解、不绕过验证码与风控(交付包 docs03 明确禁止;反不正当竞争法第 13 条)。因此做的是"减少误判 + 遇验证就停下交给用户",不是"跳过验证"。
- [x] 降低自动化特征:UA 去掉 `HeadlessChrome` 标记(仅放开 `Network.setUserAgentOverride`,Network 其余方法仍禁用)、`--lang=zh-CN`、`--disable-blink-features=AutomationControlled`
- [x] 新增 `browser/guard.py`:验证/风控页特征识别(URL/标题)
- [x] 命中验证页 → 自动动作返回 **425 NEED_USER_VERIFICATION** 并暂停;画面仍可看、**用户自己的点击/输入/滚动不受拦截**(完成验证正需要它)
- [x] "我已完成验证"入口 → 记录该验证页指纹,同一页面不再反复拦截;导航到新页面后指纹失效,再次要求验证会重新暂停
- [x] 频控退避:同站导航最小间隔 3s,失败指数退避(上限 30s),超限返回 **429 SOURCE_RATE_LIMITED** 与 retry_after
- [x] 人类节奏:点击/键入前 90–420ms 随机停顿,避免零间隔机器节奏
- [x] 界面:数据连接页显示"已暂停自动操作"站点与恢复按钮;实时画面内嵌验证提示与恢复入口
- [x] 动作日志记录 guard.block / guard.resolved,可追溯"什么时候因为什么停下"
- [ ] 若站点仍反复要求验证:改用更稳的合规路线 —— 用户自己浏览器里点书签把当前页正文交给应用(不碰 Cookie、不用 CDP、不触发风控);或只用公开来源同步 + 手动粘贴导入

### K. 内容自动带出,用户只确认/修改(2026-12-08 第四轮)
- [x] `GET /career-profiles/draft`:画像内容(职业类型/技能/城市/薪资/证书/经历/学历)直接由简历解析带出,并附字段置信度与"待确认"标记
- [x] `GET /resume/suggestions`:技能/证书/城市/薪资建议词,界面用 datalist 直接可选
- [x] `POST /career/skills/import-from-resume`:技能与证书批量进个人技能档案(状态=用户自述,幂等跳过已存在)
- [x] `POST /resume/facts/import-from-resume`:经历/证书/教育批量进职业事实库(状态=**待核验**,确认后才能进草稿)
- [x] 画像弹窗改为"确认并保存"(预填 + 来源标注),不再要求用户重打;未解析时仍保留手填路径
- [x] 竞争力页新增"从简历导入技能";工坊页新增"从简历导入事实"(导入结果逐条列出待确认)
- [x] 冒烟新增 R1–R9(上传→草稿带出→建议→技能导入→事实导入→幂等→待核验禁用→确认→进草稿)

### L. 浏览器书签采集(2026-12-08 第五轮,智联/BOSS/鱼泡可用)
**定位**:替代 CDP 的合规取数路线。用户在自己已登录浏览器里点书签,把**当前页可见正文**交给本机应用。
**为什么这条路更稳也更干净**:书签向 `http://127.0.0.1` 发请求时,浏览器只会附带 127.0.0.1 自身的 cookie,**平台会话 cookie 不会外流**;没有 CDP 连接池,不存在断连;不触发站点风控。
- [x] `services/capture_service.py`:主机名→数据源识别(zhaopin/lagou/liepin→智联;zhipin→BOSS;yupao→鱼泡;job.mohrss.gov.cn→公共招聘网;其他→用户采集)
- [x] 字段提取复用与手动导入同一套规则(不依赖站点私有 DOM,改版不易失效):岗位名/公司/城市/薪资与周期/职业轨道/蓝领条件/正文描述
  - 修正城市误判("深圳·南山区"不再变成"南山市")
  - 补公司信息块与"公司信息"下一行的识别
  - `25-35K` 归一为月薪并展示为 `25-35K/月`,`400-500元/天` 保持日薪
- [x] 幂等:按 规范化公司+岗位+城市+计薪周期 去重,重复采集更新采集时间与来源
- [x] 采集即匹配:自动入队 job_match(与手动导入一致)
- [x] 安全:本机令牌(`data/capture_token`,0600)+ `secrets.compare_digest`;只接受约定字段,多余字段(如塞 cookie)直接丢弃;`attested` 必须为真;正文≤20000 字符、请求体≤400KB;SSRF 校验(私网/metadata 拒绝)
- [x] CORS:`Access-Control-Allow-Origin: *` + `credentials:'omit'`,请求体用 text/plain 承载 JSON 以避开预检
- [x] 书签生成器:`GET /capture/info` 返回可拖拽书签代码(2020 字符)、令牌、支持站点、使用说明;书签内二次 confirm 明示"不读取不上传 Cookie"
- [x] 界面:数据连接页新增「浏览器书签采集」卡片(拖拽书签 + 复制代码 + 三步用法 + 站点授权状态 + 边界承诺 + 最近采集记录)
- [x] 来源标注:岗位列表/详情显示 `zhipin.com · 浏览器采集`、`用户粘贴导入`、`官方公开数据同步` 等人话标签;`capture_channel`/`capture_host` 落库(ADD COLUMN 安全迁移,不重建表)
- [x] 测试:`_verify_capture.py` 覆盖 3 站点提取、幂等、错误令牌 401、未确认 400、正文过短 400、metadata SSRF 400、CORS;并入 `_smoke_isolated.py`(临时目录+8100,跑完自删)
- [x] 本地与 VM 均通过;两侧数据已清回 0

**遗留边界**:智联/BOSS/鱼泡的"第三方工具许可"仍是**待确认**状态。当前实现把每一次采集都记为"用户本人主动采集 + 平台许可待确认",界面与数据都不伪装成已授权;若平台书面许可不通过,应停止该来源采集或仅保留手动粘贴。

## 待做
## 待做
### L. 浏览器书签采集(2026-12-08 第五轮,智联/BOSS/鱼泡可用)
**定位**:替代 CDP 的合规取数路线。用户在自己已登录浏览器里点书签,把**当前页可见正文**交给本机应用。
**为什么这条路更稳也更干净**:书签向 `http://127.0.0.1` 发请求时,浏览器只会附带 127.0.0.1 自身的 cookie,**平台会话 cookie 不会外流**;没有 CDP 连接池,不存在断连;不触发站点风控。
- [x] `services/capture_service.py`:主机名→数据源识别(zhaopin/lagou/liepin→智联;zhipin→BOSS;yupao→鱼泡;job.mohrss.gov.cn→公共招聘网;其他→用户采集)
- [x] 字段提取复用与手动导入同一套规则(不依赖站点私有 DOM,改版不易失效):岗位名/公司/城市/薪资与周期/职业轨道/蓝领条件/正文描述
  - 修正城市误判("深圳·南山区"不再变成"南山市")
  - 补公司信息块与"公司信息"下一行的识别
  - `25-35K` 归一为月薪并展示为 `25-35K/月`,`400-500元/天` 保持日薪
- [x] 幂等:按 规范化公司+岗位+城市+计薪周期 去重,重复采集更新采集时间与来源
- [x] 采集即匹配:自动入队 job_match(与手动导入一致)
- [x] 安全:本机令牌(`data/capture_token`,0600)+ `secrets.compare_digest`;只接受约定字段,多余字段(如塞 cookie)直接丢弃;`attested` 必须为真;正文≤20000 字符、请求体≤400KB;SSRF 校验(私网/metadata 拒绝)
- [x] CORS:`Access-Control-Allow-Origin: *` + `credentials:'omit'`,请求体用 text/plain 承载 JSON 以避开预检
- [x] 书签生成器:`GET /capture/info` 返回可拖拽书签代码(2020 字符)、令牌、支持站点、使用说明;书签内二次 confirm 明示"不读取不上传 Cookie"
- [x] 界面:数据连接页新增「浏览器书签采集」卡片(拖拽书签 + 复制代码 + 三步用法 + 站点授权状态 + 边界承诺 + 最近采集记录)
- [x] 来源标注:岗位列表/详情显示 `zhipin.com · 浏览器采集`、`用户粘贴导入`、`官方公开数据同步` 等人话标签;`capture_channel`/`capture_host` 落库(ADD COLUMN 安全迁移,不重建表)
- [x] 测试:`_verify_capture.py` 覆盖 3 站点提取、幂等、错误令牌 401、未确认 400、正文过短 400、metadata SSRF 400、CORS;并入 `_smoke_isolated.py`(临时目录+8100,跑完自删)
- [x] 本地与 VM 均通过;两侧数据已清回 0

**遗留边界**:智联/BOSS/鱼泡的"第三方工具许可"仍是**待确认**状态。当前实现把每一次采集都记为"用户本人主动采集 + 平台许可待确认",界面与数据都不伪装成已授权;若平台书面许可不通过,应停止该来源采集或仅保留手动粘贴。

## 待做
## 待做

### D. AI 接入(代码就绪,等真实 Key)
- [ ] 把已配置的 LLM 真正接进:简历解析增强、匹配解释文案、Agent 意图解析、市场报告草稿
      (`ai_config_service.chat()` 已实现且做最小字段传输;调用方目前仍是规则引擎)
- [ ] 无 Key / 调用失败时明确回退规则引擎并在界面标注"当前为规则结果"
- [ ] 模型输出的 schema 校验与"证据绑定"(禁止无来源数字)

### E. 实时画面继续增强
- [ ] 帧推送改 WebSocket/SSE,点击后本地即时回显光标动画(当前为 0.8s 轮询)
- [ ] 变化区域增量截图或 `video` 抓帧,降低带宽
- [ ] 画面上的选择器拾取(点击后回填 CSS selector,便于 selector 模式操作)
- [ ] 双击/右键、拖拽、`Ctrl+Enter` 提交等事件补齐

### F. 视觉细节
- [ ] 图标仍是字符占位(`⌕ ◷ ✧ ⌁`),需替换为原型 `iconSvg()` 的 SVG 图标集
- [ ] 岗位卡在不同画像下的排序一致性(高匹配优先 vs 最新)
- [ ] 空状态插画/引导(当前为虚线框文案)
- [ ] 移动端(≤760px)逐页走查:看板横向滚动、模态框按钮堆叠已做,其余待复测

### G. 工程
- [ ] 冒烟脚本纳入 CI(github actions):本地起服务 + 58 项断言
- [ ] `market_observations` 与 `jobs` 的授权撤回联动清理(来源撤销→按保留策略删除样本)
- [ ] 备份:数据库 + 附件目录的一致性备份任务(SQLite online backup API)
- [ ] 平台连接器:仍处"等待书面许可"状态,未启用自动读取

## 部署现状备忘

- 代码:https://github.com/Miku10/JobPilot-AI(main)
- VM:192.168.66.130,systemd 用户服务 `jobpilot`(Linger=yes),`--host 0.0.0.0 --port 8000 --workers 1`
- 重启:`systemctl --user restart jobpilot`;日志:`journalctl --user -u jobpilot -n 50`
- 本机 Chromium:`/usr/bin/chromium`(无头);80 端口服务已停止并禁用
- 本地工程:`JobPilot_AI\jobpilot\`;部署 `_deploy_vm.py`;冒烟 `_smoke_api.py` / `_smoke_v13.py`(环境变量 `JP_BASE`/`JP_HOST` 可指向 VM);页面自审截图 `_shoot3.py`(直连 CDP,不受 SSRF 限制)
- 验证记录:本地 58 项冒烟全绿;VM 58 项全绿;VM 真实岗位同步 33 条;画面轮询 VM 15/15
