"""Minimal NSKeyedArchiver decoder (used for MBFile records in Manifest.db)."""
from __future__ import annotations

import plistlib

_MAX_DEPTH = 64


def unarchive(data) -> object:
    """Decode an NSKeyedArchiver plist (bytes or already-loaded dict)."""
    pl = plistlib.loads(data) if isinstance(data, (bytes, bytearray)) else data
    if not isinstance(pl, dict) or "$objects" not in pl:
        return pl
    objs = pl["$objects"]
    top = pl.get("$top", {})
    root = top.get("root", next(iter(top.values()), None)) if top else None

    def res(x, depth=0):
        if depth > _MAX_DEPTH:
            return None
        if isinstance(x, plistlib.UID):
            if x.data >= len(objs):
                return None
            return res(objs[x.data], depth + 1)
        if isinstance(x, str) and x == "$null":
            return None
        if isinstance(x, dict):
            if "$class" in x:
                cls_obj = res_raw(x["$class"])
                cls = cls_obj.get("$classname") if isinstance(cls_obj, dict) else None
                if cls in ("NSMutableData", "NSData"):
                    return res(x.get("NS.data"), depth + 1)
                if cls in ("NSArray", "NSMutableArray", "NSSet", "NSMutableSet", "NSOrderedSet"):
                    return [res(o, depth + 1) for o in x.get("NS.objects", [])]
                if cls in ("NSDictionary", "NSMutableDictionary"):
                    keys = x.get("NS.keys", [])
                    vals = x.get("NS.objects", [])
                    return {str(res(k, depth + 1)): res(v, depth + 1) for k, v in zip(keys, vals)}
                if cls in ("NSString", "NSMutableString"):
                    return x.get("NS.string")
                if cls == "NSDate":
                    return {"$date_mac": x.get("NS.time")}
                out = {k: res(v, depth + 1) for k, v in x.items() if k != "$class"}
                out["$class"] = cls
                return out
            return {k: res(v, depth + 1) for k, v in x.items()}
        if isinstance(x, list):
            return [res(i, depth + 1) for i in x]
        return x

    def res_raw(x):
        if isinstance(x, plistlib.UID) and x.data < len(objs):
            return objs[x.data]
        return x

    return res(root)
