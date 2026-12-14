"""简历解析回归测试(纯函数,不需要起服务)。

覆盖本轮修掉的三个真问题:
1. `工作经历: xxx` 单行式此前**一条经历都不产**(QA 截图里"经历 0 段");
2. `技能` 这类非经历小节标题被当成上一段经历的正文(卡片上出现"某公司 · 技能 · Python、FastAPI");
3. `期望城市: 深圳` 这类信息行被并入上一段经历的第 2、3 条详情。

顺带守住两个内容口径:
4. `20-30K` 必须识别为月薪(此前落到 negotiable,匹配里直接扣分并显示"期望(None)");
5. `求职意向：X` 必须能提出意向岗位(此前画像名退化成"长沙市 Agent")。

运行:python tests/test_resume_parse.py
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))      # <repo>/tests
REPO = os.path.dirname(HERE)                            # <repo>  = jobpilot 包目录
APP_ROOT = os.path.dirname(REPO)                        # 包含 jobpilot/ 的目录,导入根
sys.path.insert(0, APP_ROOT)
# 解析是纯函数,但模块导入会 touch 配置;指到临时目录避免污染正式 data
os.environ.setdefault("JOBPILOT_DATA_DIR", os.path.join(APP_ROOT, "_parsetest", "data"))

from jobpilot.services import resume_service  # noqa: E402
from jobpilot.services.job_service import parse_salary_text  # noqa: E402

passed, failures = 0, []


def check(name, cond, extra=""):
    global passed
    if cond:
        passed += 1
        print(f"  PASS  {name}")
    else:
        failures.append(name + (f" — {extra}" if extra else ""))
        print(f"  FAIL  {name}" + (f" — {extra}" if extra else ""))


LABEL_STYLE = """陈立
电话: 13700137000
邮箱: chen.li@example.com
教育: 本科
技能: 产品设计, SQL, Agent, 数据分析
证书: 低压电工证
工作经历: 在深圳星海智能负责智能体产品设计与落地 3 年
工作经历: 主导指标体系搭建与 A/B 实验评估
期望城市: 深圳
期望薪资: 22K-32K
"""

SECTION_STYLE = """陈立
求职意向：AI Agent 开发 / FDE
教育：本科

工作经历
2023.03 - 2025.11    软通动力（集团）股份有限公司长沙分公司    高级后端工程师
负责 Agent 平台后端,主导工具调用与权限网关设计。
2021.06 - 2023.02    长沙云帆算通科技有限公司    后端开发工程师
负责订单服务与数据管道。

技能
Python、FastAPI、Docker
"""


def entries_of(parsed):
    exp = (parsed.get("fields", {}).get("experience") or {}).get("value")
    return exp if isinstance(exp, list) else []


def main():
    print("1) 单行式「工作经历: 内容」")
    p1 = resume_service.parse_resume_text(LABEL_STYLE)
    e1 = entries_of(p1)
    check("产出经历条目", len(e1) == 2, f"实际 {len(e1)} 条")
    if e1:
        check("第一条详情来自原文", "星海智能" in " ".join(e1[0]["details"]),
              str(e1[0]["details"]))
        joined = " ".join(" ".join(e.get("details") or []) for e in e1)
        check("「期望城市/期望薪资」没有被并进经历详情",
              "期望城市" not in joined and "期望薪资" not in joined, joined[:120])

    print("2) 小节式:非经历小节必须终止上一段")
    p2 = resume_service.parse_resume_text(SECTION_STYLE)
    e2 = entries_of(p2)
    check("产出 2 段经历", len(e2) == 2, f"实际 {len(e2)} 条")
    if len(e2) == 2:
        d2 = e2[1].get("details") or []
        check("第二段不再吞掉「技能」小节",
              all(x not in ("技能", "Python、FastAPI、Docker") for x in d2), str(d2))
        check("第二段公司名完整(贪婪匹配没截断)",
              (e2[1].get("org") or "") == "长沙云帆算通科技有限公司", str(e2[1].get("org")))
        check("第一段公司名含括号集团全称",
              "软通动力" in (e2[0].get("org") or "") and "股份有限公司" in (e2[0].get("org") or ""),
              str(e2[0].get("org")))
        check("第一段识别出职位", "高级后端工程师" in (e2[0].get("role") or ""),
              str(e2[0].get("role")))

    print("3) 意向岗位与薪资周期")
    check("求职意向被识别", (p2["fields"].get("target_role") or {}).get("value") == "AI Agent 开发 / FDE",
          str((p2["fields"].get("target_role") or {}).get("value")))
    sal = parse_salary_text("20-30K")
    check("20-30K → 月薪", sal.get("period") == "month", str(sal))
    check("20-30K → 金额换算正确", (sal.get("min"), sal.get("max")) == (20000, 30000), str(sal))
    check("400-520 元/天 仍是日薪",
          parse_salary_text("400-520 元/天").get("period") == "day",
          str(parse_salary_text("400-520 元/天")))
    check("纯文本薪资不臆测周期", parse_salary_text("面议").get("period") == "negotiable",
          str(parse_salary_text("面议")))

    print("4) 姓名不被小节标题抢占")
    names = {k: (v or {}).get("value") for k, v in p2["fields"].items() if k == "name"}
    check("姓名=陈立", names.get("name") == "陈立", str(names))

    print("5) 技能被连成一串时必须拆开")
    blob = "AgentDockerFastAPIGitKubernetesLinuxMySQLPostgreSQLPythonRedisSQLSpringVue"
    got = resume_service.normalize_skills(blob)
    check("无分隔符长串被拆成多项", len(got) >= 8, str(got))
    check("拆出的每项都是词表里的词", all(g in resume_service.SKILL_VOCAB for g in got), str(got))
    check("中文顿号分隔正常",
          resume_service.normalize_skills("Python、FastAPI、Docker") == ["Python", "FastAPI", "Docker"],
          str(resume_service.normalize_skills("Python、FastAPI、Docker")))
    check("英文逗号分隔正常",
          resume_service.normalize_skills("Python, FastAPI, Docker") == ["Python", "FastAPI", "Docker"],
          str(resume_service.normalize_skills("Python, FastAPI, Docker")))
    check("单个技能不被误拆",
          resume_service.normalize_skills("Python") == ["Python"],
          str(resume_service.normalize_skills("Python")))
    check("列表里的脏字符串也被拆",
          "Docker" in resume_service.normalize_skills(["Python", blob]),
          str(resume_service.normalize_skills(["Python", blob])))

    print()
    if failures:
        print(f"{passed} passed, {len(failures)} failed")
        for f in failures:
            print("  - " + f)
        return 1
    print(f"全部通过({passed} 项)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
