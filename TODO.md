# JobPilot AI 待办清单

> 记录时间:2026-12-07(服务已停止:本地进程已杀、VM systemd 服务 stopped + uvicorn 残留进程已清、8000 端口空闲)

## 1. UI 优化(高优先 · 用户反馈"很多组件很丑")

- [ ] **全面排查非原型组件**:逐页对照 V1.3 原型(`V1.3_pack/.../prototype/index.html`)的真实 DOM 结构,凡是自创结构都替换为原型同款(目前 dashboard/jobs/monitors/agent/resumes/progress/settings/sources 已对齐一轮,但弹窗(modal)、匹配解释卡(matchBox)、浏览器面板、V1.3 四页(market/career/growth/workshop)内部仍是自创布局)
- [ ] **弹窗美化**:modal 里大量行内 style 与 list-row 堆叠,应改为原型 detail-block/detail-actions/notice-box 结构
- [ ] **空状态/加载态**:统一用原型 empty-state 样式(骨架屏可选)
- [ ] **间距与栅格**:统一 12/15/17/19/22px 层级,去掉散落的 inline style
- [ ] **图标系统**:原型用 iconSvg() SVG 图标,应用内仍是 emoji/字符占位(♧⌕✧ 等),需引入原型的 iconSvg 实现
- [ ] **深浅色一致性**:career-note/signal-pill/trend-meter 等 V1.3 类在应用内未充分使用

## 2. 实时画面改进(高优先 · 用户反馈"点击效果很差,一下子就中断了")

- [ ] **中断问题排查**:画面轮询 800ms + 每次点击后 400ms 强刷,怀疑并发请求把 CDP 连接/attach 会话打挂;需要:
  - [ ] 轮询与动作请求**串行队列**(同一 CDP 连接上避免并发 send)
  - [ ] 截图失败自动重连(现在一次 TimeoutError 就要手动刷新整页)
  - [ ] attach 缓存失效后的自动 re-attach(target 关闭/导航后 sessionId 失效)
- [ ] **点击体验**:点击后画面延迟高(截图->传输->渲染);改为 SSE/WebSocket 推帧 + 只重传变化区域,或点击本地立即回显光标动画
- [ ] **输入体验**:键入逐字符 KeyEvents 慢;改 `Input.insertText` 一次插入,再补 Enter 键支持
- [ ] **滚动**:当前 wheel 事件写死 deltaY=300;接入画面上的真实滚轮/触摸板手势
- [ ] **画质/带宽**:quality 参数暴露到前端滑杆;弱网自动降帧

## 3. 相关小项

- [ ] AI Key 实配后:匹配解释/简历定制草稿/Agent 意图解析切 LLM(ai_config_service.chat 已就绪,调用方还是规则引擎)
- [ ] 屏幕镜像的 mousePressed/mouseReleased 补 `buttons` 字段,部分站点需要
- [ ] VM 服务的 `Restart=on-failure` 在人工 stop 后仍显示 failed,可改为 `Restart=on-success` 或接受现状

## 部署现状备忘

- VM:192.168.66.130,服务名 `jobpilot`(user service,已停止);chromium 已装(/usr/bin/chromium)
- 重启命令:`systemctl --user start jobpilot`
- 代码:github.com/Miku10/JobPilot-AI(main,commit 27ba974)
- 本地工程:`JobPilot_AI\jobpilot\`,部署脚本 `_deploy_vm.py`,冒烟 `_smoke_api.py`/`_smoke_v13.py`(环境变量 JP_BASE/JP_HOST)
