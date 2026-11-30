"""Import Clash node data into a self-contained, offline-capable profile."""
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

import yaml


class ProxyError(Exception):
    """A message suitable for a dialog or diagnostic log."""


LIMIT = 12 * 1024 * 1024
GROUPS = {"shared": "HARNESS-SHARED", "codex": "HARNESS-CODEX", "antigravity": "HARNESS-ANTIGRAVITY"}


def load_yaml(raw):
    if len(raw) > LIMIT:
        raise ProxyError("代理配置超过 12 MB。")
    try:
        data = yaml.safe_load(raw)
    except (ValueError, yaml.YAMLError, RecursionError):
        raise ProxyError("无法解析 YAML，请选择 Clash 格式的配置。") from None
    if not isinstance(data, dict):
        raise ProxyError("需要包含 proxies 或 proxy-providers 的 Clash YAML。")
    return data


def subscription_url(value):
    try:
        u = urlsplit(value)
        if u.hostname and (u.scheme == "https" or
                           (u.scheme == "http" and u.hostname in {"localhost", "127.0.0.1", "::1"})):
            return value
    except ValueError:
        pass
    raise ProxyError("请使用 HTTPS 订阅地址；本机测试服务也支持 HTTP。")


class SubscriptionRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        subscription_url(newurl)
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected and urlsplit(newurl).netloc != urlsplit(req.full_url).netloc:
            for key in req.headers:
                if key.lower() != "user-agent":
                    redirected.remove_header(key)
        return redirected


def fetch(url, headers=None, proxy=None):
    subscription_url(url)
    try:
        request = Request(url, headers={"User-Agent": "clash.meta/Harness", **(headers or {})})
        opener = build_opener(ProxyHandler({"https": proxy} if proxy else {}), SubscriptionRedirect())
        with opener.open(request, timeout=18) as response:
            subscription_url(response.geturl())
            return load_yaml(response.read(LIMIT + 1))
    except ProxyError:
        raise
    except Exception:
        raise ProxyError("订阅下载失败，请检查网络、订阅有效期或导入本地 YAML。") from None


def read_file(path):
    try:
        with Path(path).open("rb") as stream:
            return load_yaml(stream.read(LIMIT + 1))
    except OSError:
        raise ProxyError("无法读取所选配置文件。") from None


@dataclass
class ClashProfile:
    label: str
    path: Path
    url: str = field(default="", repr=False)
    preferred: tuple = ()


def clash_profiles(root=None):
    folder = (Path(root) if root else Path.home() / ".config" / "clash") / "profiles"
    try:
        data = read_file(folder / "list.yml")
    except ProxyError:
        return [], 0
    rows = []
    selected = 0
    for index, entry in enumerate(data.get("files") or []):
        if not isinstance(entry, dict):
            continue
        filename = str(entry.get("time", ""))
        if not re.fullmatch(r"[\w.-]+", filename) or Path(filename).suffix.lower() not in {".yml", ".yaml"}:
            continue
        path = folder / filename
        if not path.is_file():
            continue
        if index == data.get("index"):
            selected = len(rows)
        choices = tuple(x["now"] for x in entry.get("selected") or [] if isinstance(x, dict) and isinstance(x.get("now"), str))
        name = str(entry.get("name") or f"配置 {index + 1}")
        if "://" in name:
            name = f"配置 {index + 1}"
        rows.append(ClashProfile(name, path, entry.get("url") or "", choices))
    return rows, selected


def _nodes(items):
    if not isinstance(items, list) or not all(isinstance(x, dict) and isinstance(x.get("name"), str)
                                               and x["name"] and x.get("type") for x in items):
        raise ProxyError("节点列表格式无效。")
    if any(x["name"] in GROUPS.values() for x in items):
        raise ProxyError("配置中的节点名称与 Harness 选择组重名。")
    return items


def _provider_file(relative, file, clash_root):
    if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
        return None
    roots = [Path(file).resolve().parent]
    if clash_root:
        roots.append(Path(clash_root).resolve())
    for root in roots:
        path = (root / relative).resolve()
        if path.is_relative_to(root) and path.is_file():
            return path
    return None


def import_nodes(data, *, file=None, base_url="", clash_root=None, proxy=None):
    direct = _nodes(data.get("proxies", []))
    providers = {}
    original = data.get("proxy-providers") or {}
    if not isinstance(original, dict):
        raise ProxyError("proxy-providers 应为代理集合映射。")
    for name, provider in original.items():
        if not isinstance(name, str) or not isinstance(provider, dict):
            raise ProxyError("代理集合格式无效。")
        kind = provider.get("type")
        if kind == "inline":
            payload = provider.get("payload")
        elif kind == "file" and file:
            candidate = _provider_file(provider.get("path"), file, clash_root)
            if not candidate:
                raise ProxyError("找不到配置引用的本地代理集合。")
            payload = read_file(candidate).get("proxies")
        elif kind == "http":
            target = urljoin(base_url, provider.get("url") or "")
            headers = {k: v[0] if isinstance(v, list) and v else v for k, v in (provider.get("header") or {}).items()}
            # CFW migrations can use its cached provider even with the client offline.
            cached = _provider_file(provider.get("path"), file, clash_root) if file and clash_root else None
            payload = (read_file(cached) if cached else fetch(target, headers, proxy=proxy)).get("proxies")
        else:
            raise ProxyError("此代理集合无法导入，请提供含节点的 YAML 或可访问的代理集合。")
        converted = {k: v for k, v in provider.items() if k in {"filter", "exclude-filter", "exclude-type", "override"}}
        providers[name] = dict(converted, type="inline", payload=_nodes(payload))
    if not direct and not any(p["payload"] for p in providers.values()):
        raise ProxyError("配置中没有可用节点。请选择具体的订阅配置文件。")
    # Preserve only groups needed by chained outbound nodes. Intake never copies
    # system DNS, TUN, controllers, listeners, rules or dashboard configuration.
    source_groups = {g["name"]: g for g in data.get("proxy-groups") or [] if isinstance(g, dict) and isinstance(g.get("name"), str)}
    all_nodes = direct + [n for p in providers.values() for n in p["payload"]]
    dependencies = [n.get("dialer-proxy") for n in all_nodes]
    dependencies.extend(p.get("override", {}).get("dialer-proxy") for p in providers.values())
    groups = {}
    while dependencies:
        name = dependencies.pop()
        if name in source_groups and name not in groups:
            if name in GROUPS.values():
                raise ProxyError("链式代理组与 Harness 选择组重名。")
            groups[name] = source_groups[name]
            dependencies.extend(groups[name].get("proxies") or [])
    return {"proxies": direct, "proxy-providers": providers, "proxy-groups": list(groups.values())}
