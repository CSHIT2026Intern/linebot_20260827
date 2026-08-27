"""
醫院評鑑等級對照模組
------------------
資料來源：衛生福利部評鑑合格之醫院名單（政府資料開放平台，勞動部提供）
下載網址：https://apiservice.mol.gov.tw/OdService/download/A17000000J-020028-cAw
資料集頁面：https://data.gov.tw/dataset/6271

104 的職缺資料完全沒有「醫院評鑑等級」這個欄位，這是為什麼要另外接一份
官方名單來補足這個資訊。

比對邏輯（重要，務必看懂再用）：
    104 上的醫院名稱（hospital_jobs.hospital_name）常常跟官方名單的正式
    名稱對不完全一樣，會多一些字，例如：
        104：奇美醫院_奇美醫療財團法人柳營奇美醫院
        官方：奇美醫療財團法人柳營奇美醫院
    或是反過來，官方名稱比較完整：
        104：光田醫療社團法人光田綜合醫院
        官方：光田醫療社團法人光田綜合醫院及其大甲院區

    因此比對用「雙向包含」邏輯：只要官方名稱是資料庫名稱的子字串，
    或資料庫名稱是官方名稱的子字串，就視為同一間醫院。

    ⚠️ 這是「盡力而為」的比對，不保證 100% 正確，尤其像「中山醫院」這種
    很短、容易跟別的醫院搞混的名稱，或是名稱完全對不上的情況（官方名稱
    大改版、104 打錯字等），會比對不到、被歸類成「找不到等級」。
    每次用這份對照表產出報表，都應該同時列出「找不到等級」的醫院清單，
    讓使用者知道哪些資料是不完整的，不能假裝全部都比對成功。
"""

import csv
import os
from pathlib import Path
import re
import sqlite3

# 官方名單 CSV 路徑：優先吃 HOSPITAL_TIER_CSV 環境變數，沒設定就抓
# 「這支檔案所在資料夾底下的 hospital_tier_reference.csv」，不要寫死絕對路徑。
TIER_REFERENCE_CSV = os.environ.get(
    "HOSPITAL_TIER_CSV",
    str(Path(__file__).resolve().parent / "hospital_tier_reference.csv"),
)


def parse_tier_from_result(result_text: str) -> str:
    """
    從官方欄位「醫院評鑑評鑑結果」（例如「醫院評鑑優等（醫學中心）」）
    抓出括號裡的等級文字。

    可能的結果：醫學中心、區域醫院、地區醫院、區域醫院－準醫學中心
    （最後這種算「準醫學中心」，跟正式醫學中心不同，呼叫端要自己決定
    要不要把它算進「醫學中心」這個分類，不能自動當作醫學中心，
    這是評鑑等級較低一級但即將升等的醫院，人資如果真的要嚴格區分
    醫學中心，這種要另外標注清楚）
    """
    match = re.search(r"（(.+?)）", result_text)
    return match.group(1) if match else "未知"


def load_official_hospital_list(csv_path: str = TIER_REFERENCE_CSV) -> list:
    """讀取官方名單，回傳 [{"county":..., "hospital_name":..., "tier":...}, ...]"""
    result = []
    with open(csv_path, encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            result.append({
                "county": row["所在縣市"],
                "hospital_name": row["醫院名稱"],
                "tier": parse_tier_from_result(row["醫院評鑑評鑑結果"]),
            })
    return result


def normalize_hospital_name(name: str) -> str:
    """正規化醫院名稱用於比對：
    - 「臺」「台」在地址/機構名稱裡經常混用（例如「臺北榮民總醫院」vs
      「台北榮民總醫院」），統一轉成「台」再比對，避免異體字差異讓明明
      是同一間醫院的名稱比對失敗。
    - 各種全形/半形括號符號也常混用（一般圓括號「（）」vs「()」、
      角括號「〈〉」vs「()」），一併統一成半形圓括號再比對。
      實測案例：
        「高雄市立小港醫院(委託財團法人私立高雄醫學大學經營)」
        跟官方名單「高雄市立小港醫院（委託財團法人私立高雄醫學大學經營）」
        只差括號全半形；
        「衛生福利部雙和醫院(委託臺北醫學大學興建經營)」
        跟官方名單「衛生福利部雙和醫院〈委託臺北醫學大學興建經營〉」
        用的是角括號跟一般括號的差異。
      正規化前這兩種都完全比對不到。
    - 全形破折號「－」跟半形連字號「-」也會混用，一併統一成半形。

    ⚠️ 這裡只處理「確定是同一間醫院、只是寫法不同」的正規化，不做模糊比對
    （例如不會把「宏仁醫院」跟「健仁醫院」當成同一間）——中文醫院名稱
    common pattern 很多，字面相似的極大多數其實是完全不同的醫院，
    誤判配對比誠實地配不到還要糟糕（等於在報表裡塞進錯的等級資料）。
    """
    return (
        name.replace("臺", "台")
        .replace("（", "(").replace("）", ")")
        .replace("〈", "(").replace("〉", ")")
        .replace("－", "-")
    )


def build_hospital_tier_map(db_hospital_names: list, csv_path: str = TIER_REFERENCE_CSV) -> dict:
    """
    把資料庫裡實際出現過的醫院名稱，對照到官方評鑑等級。

    參數：
        db_hospital_names: 從資料庫 SELECT DISTINCT hospital_name 撈出來的
                            真實名稱清單（一定要用真實資料，不要用背出來的
                            名單，這是之前踩過的坑）
        csv_path: 官方名單 CSV 路徑

    回傳：
        {
            "matched": {資料庫裡的醫院名稱: {"tier": ..., "county": ..., "official_name": ...}, ...},
            "unmatched": [沒比對到的資料庫醫院名稱, ...]
        }
    """
    official_list = load_official_hospital_list(csv_path)

    matched = {}
    unmatched = []

    for db_name in db_hospital_names:
        norm_db_name = normalize_hospital_name(db_name)

        # 比對優先順序：
        #   1. 完全相同（正規化後）— 最可靠，直接採用
        #   2. 沒有完全相同的話，才退而求其次找「雙向包含」裡最長（最精確）
        #      的那一筆 —— 這是為了正確處理「臺中榮民總醫院」跟
        #      「臺中榮民總醫院嘉義分院」這種母院/分院都存在時的情況，
        #      分院名稱比較長、比較精確，資料庫裡如果是分院的名稱，
        #      不該被誤配到母院
        found = None
        for official in official_list:
            if normalize_hospital_name(official["hospital_name"]) == norm_db_name:
                found = official
                break

        if not found:
            candidates = []
            for official in official_list:
                norm_official_name = normalize_hospital_name(official["hospital_name"])
                if norm_official_name in norm_db_name or norm_db_name in norm_official_name:
                    candidates.append(official)
            found = max(candidates, key=lambda o: len(o["hospital_name"])) if candidates else None
        if found:
            matched[db_name] = {
                "tier": found["tier"],
                "county": found["county"],
                "official_name": found["hospital_name"],
            }
        else:
            unmatched.append(db_name)

    return {"matched": matched, "unmatched": unmatched}


if __name__ == "__main__":
    # 自我測試：用幾個實際在 104 資料裡出現過的醫院名稱格式來驗證比對邏輯
    test_db_names = [
        "奇美醫院_奇美醫療財團法人柳營奇美醫院",
        "光田醫療社團法人光田綜合醫院",
        "童綜合醫療社團法人童綜合醫院",
        "中國醫藥大學附設醫院",
        "亞洲大學附屬醫院",
        "衛生福利部苗栗醫院",
        "怡仁綜合醫院",
        "中山醫療社團法人中山醫院",  # 故意放一個官方名單裡沒有的，測試「找不到」的情況
    ]

    result = build_hospital_tier_map(test_db_names)

    print("=== 比對成功 ===")
    for db_name, info in result["matched"].items():
        print(f"{db_name}\n  → {info['official_name']}（{info['tier']}，{info['county']}）")

    print("\n=== 比對不到（要讓使用者知道，不能假裝沒事）===")
    for name in result["unmatched"]:
        print(f"  {name}")
