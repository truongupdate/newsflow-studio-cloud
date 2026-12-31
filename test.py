import requests
import json
import time
import random

COOKIE_STRING = "c_user=YOUR_UID; xs=YOUR_XS; datr=XXXX; ..."

def parse_cookie(cookie_str):
    cookies = {}
    for item in cookie_str.split(";"):
        if "=" in item:
            key, val = item.strip().split("=", 1)
            cookies[key] = val
    return cookies

cookies = parse_cookie(COOKIE_STRING)

headers = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Accept": "*/*",
    "Accept-Language": "vi-VN,vi;q=0.9,en-US;q=0.8",
    "Content-Type": "application/x-www-form-urlencoded",
    "X-FB-Friendly-Name": "SearchResultsPageQueryRelayPreloader",
    "X-FB-LSD": cookies.get("xs", "")[:10],  # Lấy từ cookie
    "Origin": "https://www.facebook.com",
    "Referer": "https://www.facebook.com/search/groups/?q=li%C3%AAn+qu%C3%A2n",
    "Sec-Fetch-Site": "same-origin",
    "Sec-Fetch-Mode": "cors",
}

def get_doc_id_and_lsd():
    """Lấy doc_id từ trang search thật"""
    res = requests.get(
        "https://www.facebook.com/search/groups/?q=liên+quân",
        headers={"User-Agent": headers["User-Agent"]},
        cookies=cookies
    )
    
    # Tìm doc_id trong HTML
    import re
    doc_ids = re.findall(r'"doc_id":"(\d+)"', res.text)
    lsd = re.findall(r'"LSD",\[\],{"token":"([^"]+)"', res.text)
    
    print(f"Doc IDs tìm được: {doc_ids[:5]}")
    print(f"LSD token: {lsd[:2]}")
    return doc_ids, lsd

def search_groups(keyword, max_pages=10):
    group_ids = {}
    cursor = None

    # ✅ Lấy doc_id động
    doc_ids, lsd_list = get_doc_id_and_lsd()
    
    if not doc_ids:
        print("❌ Không lấy được doc_id - Cookie có thể đã hết hạn!")
        return {}
    
    doc_id = doc_ids[0]
    lsd_token = lsd_list[0] if lsd_list else ""
    print(f"✅ Dùng doc_id: {doc_id}, LSD: {lsd_token}")

    # Thêm LSD vào header
    headers["X-FB-LSD"] = lsd_token

    for page in range(max_pages):
        variables = {
            "allow_streaming": False,
            "args": {
                "callsite": "COMET_GLOBAL_SEARCH",
                "config": {"exact_match": False, "high_confidence_limit": 0, "intercept_limit": 0, "limit": 20, "word_break_limit": 0},
                "context": {"bsid": "xxxx", "tsid": "xxxx"},
                "experience": {"encoded_server_defined_params": None, "type": "GROUPS_TAB"},
                "filters": [],
                "text": keyword
            },
            "count": 20,
            "cursor": cursor,
            "feedLocation": "SEARCH",
            "feedbackSource": 23,
            "fetch_filters": True,
            "renderLocation": None,
            "scale": 1,
            "useDefaultActor": False,
            "savedStateKey": None,
        }

        payload = {
            "variables": json.dumps(variables),
            "doc_id": doc_id,
            "server_timestamps": "true",
            "lsd": lsd_token,
        }

        try:
            res = requests.post(
                "https://www.facebook.com/api/graphql/",
                headers=headers,
                cookies=cookies,
                data=payload,
                timeout=15
            )

            # ✅ DEBUG - In ra để kiểm tra
            print(f"\n--- Trang {page+1} ---")
            print(f"Status code: {res.status_code}")
            print(f"Response (500 ký tự đầu): {res.text[:500]}")

            if res.status_code != 200:
                print("❌ Bị block hoặc cần đăng nhập lại!")
                break

            # Parse JSON an toàn
            try:
                data = res.json()
            except:
                # Đôi khi FB trả về nhiều JSON objects trên nhiều dòng
                first_line = res.text.strip().split("\n")[0]
                data = json.loads(first_line)

            edges = (
                data.get("data", {})
                    .get("serpResponse", {})
                    .get("results", {})
                    .get("edges", [])
            )

            if not edges:
                print(f"⚠️ Không có edges - keys trả về: {list(data.keys())}")
                # In sâu hơn để debug
                print(json.dumps(data, indent=2, ensure_ascii=False)[:1000])
                break

            for edge in edges:
                node = edge.get("relay_rendering_strategy", {}).get("view_model", {})
                group = node.get("profile", {})
                gid = group.get("id")
                name = group.get("name")
                members = group.get("member_count", 0)

                if gid:
                    group_ids[gid] = {
                        "id": gid,
                        "name": name,
                        "members": members,
                        "url": f"https://www.facebook.com/groups/{gid}"
                    }

            page_info = (
                data.get("data", {})
                    .get("serpResponse", {})
                    .get("results", {})
                    .get("page_info", {})
            )
            cursor = page_info.get("end_cursor")
            has_next = page_info.get("has_next_page", False)

            print(f"✅ Trang {page+1}: +{len(edges)} nhóm | Tổng: {len(group_ids)}")

            if not has_next:
                break

            time.sleep(random.uniform(2, 4))

        except Exception as e:
            print(f"❌ Lỗi: {e}")
            import traceback
            traceback.print_exc()
            break

    return group_ids

# CHẠY
results = search_groups("liên quân", max_pages=15)
print(f"\n✅ Tổng cộng: {len(results)} nhóm")

with open("groups.json", "w", encoding="utf-8") as f:
    json.dump(list(results.values()), f, ensure_ascii=False, indent=2)