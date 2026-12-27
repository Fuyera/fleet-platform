"""中文公开演示使用天地图在线服务。这里仅校验配置格式，授权范围由运营方核对。"""

import os
import re


def hosted_basemap() -> dict[str, str]:
    # 浏览器会直接请求地图，专用浏览器 Key 必须在服务商侧绑定演示域名。
    key = os.environ.get("VIOT_TDT_BROWSER_KEY", "").strip()
    number = os.environ.get("VIOT_TDT_REVIEW_NO", "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", key):
        raise ValueError("请配置演示域名专用的 VIOT_TDT_BROWSER_KEY，勿使用服务端密钥")
    if not re.fullmatch(r"GS(?:\(20[0-9]{2}\)|（20[0-9]{2}）)[0-9]{1,8}号", number):
        raise ValueError("VIOT_TDT_REVIEW_NO 须为天地图当前所用底图的完整审图号")
    return {"provider": "tianditu", "key": key, "review": number}
