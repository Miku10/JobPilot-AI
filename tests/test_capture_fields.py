"""采集中「公司名」与去重键的回归测试(纯函数)。

实测问题:同一岗位页抓两次,一次得到公司"某某智能科技"(来自页面标题尾巴),
一次得到"深圳·南山区·科技园"(把城市行当成公司名)——公司维度不稳,
于是去重键不同,同一个岗位入库两条。

运行:python tests/test_capture_fields.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
APP_ROOT = os.path.dirname(REPO)
sys.path.insert(0, APP_ROOT)
os.environ.setdefault("JOBPILOT_DATA_DIR", os.path.join(APP_ROOT, "_captest", "data"))

from jobpilot.services import capture_service as cs  # noqa: E402

BOSS_TEXT = """AI产品经理
25-35K
深圳·南山区·科技园
3-5年 本科
岗位职责:
1、负责智能体产品的规划与设计,主导 Agent 工作流落地;
2、推动大模型能力在业务场景应用。
公司信息
某某智能科技有限公司 · 不需要融资 · 100-499人"""

passed, failures = 0, []


def check(name, cond, extra=""):
    global passed
    if cond:
        passed += 1
        print(f"  PASS  {name}")
    else:
        failures.append(name + (f" — {extra}" if extra else ""))
        print(f"  FAIL  {name}" + (f" — {extra}" if extra else ""))


def main():
    for label, title in (("页面标题含公司", "AI产品经理-某某智能科技"),
                         ("页面标题只有岗位", "AI产品经理")):
        got = cs._guess_company(BOSS_TEXT, title)
        check(f"{label}:取到结构化公司名", got == "某某智能科技有限公司", repr(got))

    # 这个兜底函数只做"整页扫行";它**不该**把带「·」的城市/融资行当公司。
    # 返回空是可接受的结果 —— 结构化"公司信息"块由 _guess_company 负责。
    got = cs._guess_company_from_text(BOSS_TEXT)
    check("城市行不再被当成公司", "科技园" not in got and "南山区" not in got, repr(got))

    k1 = cs._dedupe("某某智能科技有限公司", "AI产品经理", "深圳市", "month", "zhipin.com")
    k2 = cs._dedupe("某某智能科技有限公司", "AI产品经理", "深圳市", "month", "zhipin.com")
    check("同一岗位的去重键稳定", k1 == k2, f"{k1} vs {k2}")

    k_city = cs._dedupe("深圳·南山区·科技园", "AI产品经理", "深圳市", "month", "zhipin.com")
    check("把城市当公司会算出不同的键(这正是重复入库的原因)", k_city != k1)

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
