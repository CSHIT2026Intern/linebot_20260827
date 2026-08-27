"""
classify.py

Deterministic rule-based classifier for job titles.

Design goals (as requested):
- No intermediate "待覆核" / ambiguous state — every job gets a definite category.
- If the job title lacks科別/department information but clearly indicates a profession
  (e.g. 護理師, 藥師, 醫檢師), classify as "<職業> - 未標明科別" (honest fallback).
- matched return value lists the keyword hits that produced the classification.

The public API used by build_data_sqlite.py is:
  classify(title: str) -> (category: str, ambiguous: bool, matched: List[str])

We always return ambiguous=False.
"""
from typing import List, Tuple
import re


DEPT_KEYWORDS = {
    # ICU / emergency / OR / specific nursing areas
    "ICU": [r"\bICU\b", r"加護", r"重症"],
    "急診": [r"急診"],
    "手術室": [r"手術室", r"手術"],
    "門診": [r"門診"],
    "兒科": [r"兒科", r"小兒科"],
    "婦產科": [r"婦產科", r"產科", r"婦科"],
    "內科": [r"內科", r"內科綜合"],
    "外科": [r"外科"],
    "放射科": [r"放射"],
    "檢驗科": [r"檢驗", r"醫檢"],
    "藥局/藥學": [r"藥師", r"藥局"],
    "復健科": [r"復健", r"物理治療", r"職能治療"],
    "牙科": [r"牙科", r"牙醫"],
    "精神科": [r"精神科", r"身心"],
    # 以下三項是從 LLM fallback 抽樣結果回頭補的缺項：
    # 這些職稱原本卡在「LLM 也判斷不出來」，是因為 ALLOWED_DEPARTMENTS
    # 清單裡根本沒有這些選項可選，不是職稱本身模糊。
    "健檢/健康管理": [r"健檢", r"健康管理中心", r"健康管理", r"職場護理", r"勞工健康"],
    "長照/護理之家": [r"護理之家", r"長期照護", r"長照", r"居家護理"],
    "感染管制": [r"感染管制", r"感染管控", r"感染管理"],
    # 這兩項是回頭檢查 PDF 樣本時發現的既有缺漏（洗腎室護理師、醫學美容中心-
    # 護理師 都曾在報表明細裡出現過，之前的清單沒收錄）：
    "洗腎/透析": [r"洗腎", r"透析"],
    "醫學美容": [r"醫學美容", r"美容中心"],
}

# Map the human-friendly dept keys above to canonical department names used
# across the report. This helps normalize variants like '放射科' / '放射' ->
# '放射/影像'. Keys here match the keys used in DEPT_KEYWORDS.
CANONICAL_DEPT = {
    "ICU": "加護/重症",
    "急診": "急診",
    "手術室": "手術/麻醉",
    "門診": "門診",
    "兒科": "兒科",
    "婦產科": "婦產科",
    "內科": "內科",
    "外科": "外科",
    "放射科": "放射/影像",
    "檢驗科": "病理/檢驗",
    "藥局/藥學": "藥劑科",
    "復健科": "復健/物理治療",
    "牙科": "牙科",
    "精神科": "精神科",
    "健檢/健康管理": "健檢/健康管理",
    "長照/護理之家": "長照/居家護理",
    "感染管制": "感染管制",
    "洗腎/透析": "洗腎/透析",
    "醫學美容": "醫學美容",
}

PROFESSION_KEYWORDS = {
    # 個案管理師/個管師/個案護理師：常由護理背景轉任，但職務內容（個案追蹤、
    # 跨科協調）跟一般病房護理師差異很大，獨立分類，不併入護理師統計，
    # 也不併入非醫護。這條要放在「護理師」之前檢查——「個案護理師」這種
    # 字串裡剛好也包含「護理師」三個字，如果順序放反，會被下面的「護理師」
    # 規則先搶走，永遠判斷不到這條更精確的分類。
    "個案管理師": [r"個案管理師", r"個管師", r"個案管理", r"個案護理師"],
    "護理師": [r"護理師", r"護理人員", r"護理人員"],
    # 護理助理/護佐/病房助理/護理佐理員：臨床輔助人力，跟護理師是不同職稱、不同薪資結構。
    "護理助理": [r"護理助理", r"護理員", r"護佐", r"病房助理", r"供應室護佐", r"護理佐理員"],
    # 照顧服務員/照服員/看護：跟「護理師」是不同職業，職缺內容、薪資結構都不同，
    # 不該混進護理師的科別統計裡拉低/拉高護理師的薪資中位數。
    # 這條要放在「護理師」之前檢查（見 classify() 內的優先序處理），
    # 避免「護理部-XX照顧服務員」這種標題被下面寬鬆的 r"護理" fallback
    # 誤判成護理師。
    "照顧服務員": [r"照顧服務員", r"照服員", r"看護工", r"看護員"],
    "藥師": [r"藥師"],
    "醫檢師": [r"醫檢師", r"醫事檢驗師"],
    "放射師": [r"放射師", r"放射技術"],
    "醫師": [r"醫師", r"醫生", r"主治醫師"],
    "物理治療師": [r"物理治療師"],
    "職能治療師": [r"職能治療師"],
    "藥事人員": [r"藥事"],
    "語言治療師": [r"語言治療師"],
    "呼吸治療師": [r"呼吸治療師"],
}

# 醫院裡常見的「非醫護」職缺類型。這些職業本身沒有「科別」這個概念——
# 人資部、資訊室就是唯一的部門本身，不會再往下細分「內科人資」這種組合，
# 所以跟上面的 PROFESSION_KEYWORDS 分開處理：
#   1. 分類結果不會加「- 未標明科別」後綴，直接用職業名稱本身當分類
#   2. 不會觸發 dept_llm_fallback 的 LLM 補判斷（問 LLM「這是哪個科別」
#      對這類職缺沒有意義，問了也只會拿到「無法判斷」，白白浪費 API 呼叫）
#
# 這份清單是先用醫院職缺常見類型起草的（行政、人資、資訊、研究助理、社工、
# 營養師、總務、採購、保全、工務維修），實際資料裡如果還有其他常見類型
# 沒被涵蓋到，之後看 by_category 統計裡還有多少落在「其他」，再回頭補關鍵字。
NON_MEDICAL_PROFESSION_KEYWORDS = {
    "行政人員": [r"行政", r"企劃", r"文書", r"秘書", r"事務", r"辦事員"],
    "人資": [r"人資", r"人力資源", r"招募", r"人事"],
    "資訊人員": [
        r"資訊室", r"資訊人員", r"\bMIS\b", r"資訊工程師", r"軟體工程師",
        r"系統管理", r"資安", r"系統維運", r"程式設計",
    ],
    "研究助理": [r"研究助理", r"專任助理", r"計畫助理", r"研究員", r"試驗協調員"],
    "社工": [r"社工師", r"社工員", r"社會工作"],
    "營養師": [r"營養師"],
    "總務": [r"總務"],
    "採購": [r"採購"],
    "保全/警衛": [r"保全", r"警衛", r"駐衛警"],
    "工務/維修": [r"工務", r"維修", r"修繕", r"水電"],
    # 這幾類是這次從實際資料的高頻詞統計裡補上的：
    "會計/財務": [r"會計", r"出納", r"財務"],
    # 病歷、健保申報、批價、疾病分類：性質高度重疊（都是醫務行政、非臨床工作），
    # 先合併成一類，量體還不大，之後真的需要細看再拆。
    "病歷/健保行政": [r"病歷", r"健保申報", r"批價", r"疾病分類", r"掛號", r"病房書記"],
    "司機/運輸": [r"司機", r"駕駛"],
    "清潔/廚務": [r"清潔", r"廚師", r"廚工", r"餐廚", r"廚務"],
    "行銷/客服": [r"客服", r"行銷", r"公關", r"總機", r"服務台"],
    # 通用「管理師/副管理師」：注意這條要排在 PROFESSION_KEYWORDS 的
    # 「個案管理師」之後才會被檢查到（classify() 裡職業區塊先跑），
    # 所以「個案管理師」「個管師」不會被這條攔截誤判成單純行政管理職。
    "管理/專案人員": [r"管理師", r"副管理師"],
}


def normalize_category_label(dept_label: str) -> str:
    """Map a department label (one of DEPT_KEYWORDS keys) to a canonical
    department name suitable for report grouping.

    If dept_label is not recognized, return it unchanged.
    """
    if not dept_label:
        return dept_label
    return CANONICAL_DEPT.get(dept_label, dept_label)


def classification_summary(cat_list):
    """Given a list of category strings (as produced by classify), return a
    small summary dict used by build_data to decide whether category-level
    breakdowns are useful.

    Output example: {"useful": True, "unique_count": 6, "top": [(name,count), ...]}
    Heuristics used:
      - If there are fewer than 3 distinct meaningful categories -> not useful
      - If more than 70% of records are '未標明科別' or '其他' -> not useful
    """
    from collections import Counter

    if not cat_list:
        return {"useful": False, "unique_count": 0, "top": []}

    # normalize None -> '其他'
    cats = [c or '其他' for c in cat_list]
    cnt = Counter(cats)
    total = sum(cnt.values())

    # count how many are explicit '未標明科別' or '其他'
    noise = 0
    for k in list(cnt.keys()):
        if k in ('未標明科別', '未標明職務', '其他'):
            noise += cnt[k]

    unique_meaningful = len([k for k in cnt.keys() if k not in ('未標明科別', '未標明職務', '其他')])

    useful = True
    if unique_meaningful < 3:
        useful = False
    if total and (noise / total) > 0.7:
        useful = False

    top = cnt.most_common(8)
    return {"useful": useful, "unique_count": unique_meaningful, "top": top}


def _find_matches(patterns, title: str) -> List[str]:
    matches = []
    for k, pats in patterns.items():
        for p in pats:
            if re.search(p, title, flags=re.I):
                matches.append(k)
                break
    return matches


def classify(title: str) -> Tuple[str, bool, List[str]]:
    """Classify a job title.

    Returns: (category, ambiguous, matched_list)

    category is a deterministic string. ambiguous is always False under the
    new design. matched_list contains high-level keys that matched (department
    names and/or profession names).
    """
    if not title:
        return ("未標明職稱", False, [])

    t = title.strip()

    # First, find professions and departments independently
    prof_matches = _find_matches(PROFESSION_KEYWORDS, t)
    dept_matches = _find_matches(DEPT_KEYWORDS, t)

    matched = []
    matched.extend(dept_matches)
    matched.extend(prof_matches)

    # If we have both a profession and a department, prefer a combined label
    if prof_matches and dept_matches:
        # Use the first matched profession and first department to form category
        prof = prof_matches[0]
        dept = dept_matches[0]
        category = f"{prof} - {dept}"
        return (category, False, matched)

    # If we have only profession(s) but no department info -> honest fallback
    if prof_matches and not dept_matches:
        prof = prof_matches[0]
        category = f"{prof} - 未標明科別"
        return (category, False, matched)

    # If we have department matches but no clear profession, attribute to department
    if dept_matches and not prof_matches:
        dept = dept_matches[0]
        category = f"{dept} - 未標明職務"
        return (category, False, matched)

    # 非醫護職缺（行政、人資、資訊、研究助理等）：這類職業沒有「科別」概念，
    # 直接用職業名稱本身當分類，不加「- 未標明科別」後綴，也不會被送去問 LLM。
    # 這段要放在下面寬鬆的 r"藥"/r"護理" fallback 之前，不然像「藥品採購專員」
    # 會被 r"藥" 先攔截誤判成藥師，永遠輪不到「採購」這個判斷。
    non_medical_matches = _find_matches(NON_MEDICAL_PROFESSION_KEYWORDS, t)
    if non_medical_matches:
        prof = non_medical_matches[0]
        return (prof, False, non_medical_matches)

    # Fallback: try some loose profession patterns (substring checks)
    if re.search(r"護理", t, flags=re.I):
        return ("護理師 - 未標明科別", False, ["護理師"])
    if re.search(r"藥", t, flags=re.I):
        return ("藥師 - 未標明科別", False, ["藥師"])
    if re.search(r"檢驗|醫檢", t, flags=re.I):
        return ("醫檢師 - 未標明科別", False, ["醫檢師"])

    # Final fallback: classify as '其他'
    return ("其他", False, matched)


if __name__ == "__main__":
    # Quick local test output if run directly
    examples = [
        "半職護理師",
        "ICU 護理師",
        "白班兼任護理師",
        "門診藥師",
        "醫檢師（夜班）",
        "放射師 - 影像中心",
        "心臟內科護理師",
        "急診護理師",
    ]
    for ex in examples:
        print(ex, "->", classify(ex))
