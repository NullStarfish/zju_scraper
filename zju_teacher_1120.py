# -*- coding: utf-8 -*-
"""
抓取浙江大学教师主页并输出结构化 Markdown。

输出目录结构:
output/
  老师姓名/
    name.md
    image.jpg  # 如果抓到照片

输入方式:
1. output/urls.txt，每行一个主页 URL
2. 环境变量 ZJU_URLS，支持逗号或换行分隔
"""

import os
import re
import time
from html import unescape
from pathlib import Path
from typing import Dict, List, Set, Tuple
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.chrome.service import Service as ChromeService


BASE_DIR = Path(__file__).resolve().parent
SAVE_DIR = Path(os.environ.get("ZJU_SAVE_DIR", BASE_DIR / "output")).resolve()
URLS_FILE = Path(os.environ.get("ZJU_URLS_FILE", SAVE_DIR / "urls.txt")).resolve()
URLS_ENV = os.environ.get("ZJU_URLS", "").strip()
URLS_DIR = Path(os.environ.get("ZJU_URLS_DIR", BASE_DIR.parent / "College")).resolve()
DISCOVER_URLS_ENV = os.environ.get("ZJU_DISCOVER_URLS", "").strip()
DISCOVER_URLS_FILE = Path(os.environ.get("ZJU_DISCOVER_URLS_FILE", SAVE_DIR / "discover_urls.txt")).resolve()
DISCOVER_OUTPUT_FILE = Path(os.environ.get("ZJU_DISCOVER_OUTPUT_FILE", SAVE_DIR / "discovered_urls.txt")).resolve()
DISCOVER_DEBUG_DIR = Path(os.environ.get("ZJU_DISCOVER_DEBUG_DIR", SAVE_DIR / "discover_debug")).resolve()
ERROR_LOG_FILE = SAVE_DIR / "wrong.txt"
REQUEST_TIMEOUT = 30
RETRY_EACH_URL = 2

SESSION = requests.Session()
SESSION.headers.update(
    {
        "User-Agent": (
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"
        )
    }
)


def sanitize_path_name(name: str) -> str:
    name = (name or "teacher").strip()
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    return name[:80] or "teacher"


def clean_text(text: str) -> str:
    text = unescape(text or "")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.split("\n")]
    return "\n".join(line for line in lines if line)


def markdown_escape(text: str) -> str:
    return (text or "").replace("\\", "\\\\")


def get_urls() -> List[str]:
    if URLS_ENV:
        return [line.strip() for line in re.split(r"[\n,]+", URLS_ENV) if line.strip()]
    if URLS_FILE.exists():
        return [line.strip() for line in URLS_FILE.read_text(encoding="utf-8").splitlines() if line.strip()]
    if URLS_DIR.exists() and URLS_DIR.is_dir():
        urls: Set[str] = set()
        for txt_file in sorted(URLS_DIR.glob("*.txt")):
            for line in txt_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if line.startswith("https://person.zju.edu.cn/"):
                    urls.add(line)
        return sorted(urls)
    return []


def get_discover_urls() -> List[str]:
    if DISCOVER_URLS_ENV:
        return [line.strip() for line in re.split(r"[\n,]+", DISCOVER_URLS_ENV) if line.strip()]
    if DISCOVER_URLS_FILE.exists():
        return [line.strip() for line in DISCOVER_URLS_FILE.read_text(encoding="utf-8").splitlines() if line.strip()]
    return []


def fetch_html(url: str) -> str:
    response = SESSION.get(url, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    response.encoding = response.apparent_encoding or response.encoding or "utf-8"
    return response.text


def build_discovery_driver():
    options = ChromeOptions()
    options.page_load_strategy = "eager"
    options.add_argument("--headless=new")
    options.add_argument("--disable-gpu")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--ignore-certificate-errors")
    options.add_argument("--window-size=1440,2200")
    chrome_binary = "/usr/bin/chromium" if Path("/usr/bin/chromium").exists() else None
    chrome_driver = "/usr/bin/chromedriver" if Path("/usr/bin/chromedriver").exists() else None
    if chrome_binary:
        options.binary_location = chrome_binary
    driver = webdriver.Chrome(service=ChromeService(executable_path=chrome_driver), options=options) if chrome_driver else webdriver.Chrome(options=options)
    driver.set_page_load_timeout(30)
    driver.set_script_timeout(30)
    return driver


def normalize_teacher_link(href: str) -> str:
    href = (href or "").strip()
    if not href:
        return ""
    if href.startswith("//person.zju.edu.cn/"):
        href = "https:" + href
    elif href.startswith("/"):
        href = urljoin("https://person.zju.edu.cn", href)

    if not href.startswith("https://person.zju.edu.cn/"):
        return ""
    parsed = urlparse(href)
    path = parsed.path.strip("/")
    if not path:
        return ""
    reserved_paths = {
        "person",
        "index",
        "search",
        "server",
        "api",
        "public",
        "en",
        "personageNew",
        "personageNewList",
    }
    if "/" in path:
        return ""
    if path in reserved_paths:
        return ""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", path):
        return ""
    return f"https://person.zju.edu.cn/{path}"


def extract_teacher_links_from_html(html: str) -> List[str]:
    soup = BeautifulSoup(html, "lxml")
    links: Set[str] = set()
    for anchor in soup.select("a[href]"):
        normalized = normalize_teacher_link(anchor.get("href", ""))
        if normalized:
            links.add(normalized)

    patterns = [
        r'https://person\.zju\.edu\.cn/([A-Za-z0-9_.-]+)',
        r'//person\.zju\.edu\.cn/([A-Za-z0-9_.-]+)',
        r'"mapping_name"\s*:\s*"([A-Za-z0-9_.-]+)"',
        r'"mappingname"\s*:\s*"([A-Za-z0-9_.-]+)"',
        r'"url"\s*:\s*"https://person\.zju\.edu\.cn/([A-Za-z0-9_.-]+)"',
        r'/personageNew/([A-Za-z0-9_.-]+)',
    ]
    for pattern in patterns:
        for match in re.findall(pattern, html):
            normalized = normalize_teacher_link(f"https://person.zju.edu.cn/{match}")
            if normalized:
                links.add(normalized)
    return sorted(links)


def extract_teacher_links_from_state(current_url: str, html: str) -> List[str]:
    links = set(extract_teacher_links_from_html(html))
    normalized_current = normalize_teacher_link(current_url)
    if normalized_current:
        links.add(normalized_current)
    return sorted(links)


def dump_discovery_html(search_url: str, html: str) -> None:
    SAVE_DIR.mkdir(parents=True, exist_ok=True)
    DISCOVER_DEBUG_DIR.mkdir(parents=True, exist_ok=True)
    safe_name = sanitize_path_name(urlparse(search_url).path.strip("/") or "index")
    if urlparse(search_url).query:
        safe_name += "_" + sanitize_path_name(urlparse(search_url).query)
    path = DISCOVER_DEBUG_DIR / f"{safe_name}.html"
    path.write_text(html, encoding="utf-8")


def discover_teacher_urls(search_urls: List[str]) -> List[str]:
    if not search_urls:
        return []

    driver = build_discovery_driver()
    discovered: Set[str] = set()
    try:
        for search_url in search_urls:
            print(f"正在发现链接: {search_url}", flush=True)
            try:
                driver.get(search_url)
            except Exception:
                try:
                    driver.execute_script("window.stop();")
                except Exception:
                    pass

            stable_rounds = 0
            previous_count = -1
            current: List[str] = []
            for _ in range(8):
                time.sleep(2.0)
                driver.execute_script("window.scrollTo(0, document.body.scrollHeight);")
                html = driver.page_source
                current = extract_teacher_links_from_html(html)
                for item in current:
                    discovered.add(item)
                if len(current) == previous_count:
                    stable_rounds += 1
                else:
                    stable_rounds = 0
                    previous_count = len(current)
                if stable_rounds >= 2:
                    break

            # 尝试点击结果卡片和“查看更多”，从详情页反取主页链接。
            for _ in range(6):
                cards = driver.find_elements(By.CSS_SELECTOR, ".searchAdvanced .carouselItem")
                for index in range(len(cards)):
                    try:
                        cards = driver.find_elements(By.CSS_SELECTOR, ".searchAdvanced .carouselItem")
                        if index >= len(cards):
                            continue
                        card = cards[index]
                        before_url = driver.current_url
                        before_html = driver.page_source
                        driver.execute_script("arguments[0].scrollIntoView({block:'center'});", card)
                        time.sleep(0.5)
                        try:
                            card.click()
                        except Exception:
                            driver.execute_script("arguments[0].click();", card)
                        time.sleep(2.0)
                        for item in extract_teacher_links_from_state(driver.current_url, driver.page_source):
                            discovered.add(item)
                        if driver.current_url != before_url:
                            driver.back()
                            time.sleep(2.0)
                        elif driver.page_source != before_html:
                            for item in extract_teacher_links_from_state(driver.current_url, driver.page_source):
                                discovered.add(item)
                            driver.back()
                            time.sleep(2.0)
                    except Exception:
                        continue

                try:
                    more_button = driver.find_element(By.CSS_SELECTOR, ".detailMore span")
                    driver.execute_script("arguments[0].scrollIntoView({block:'center'});", more_button)
                    time.sleep(0.5)
                    try:
                        more_button.click()
                    except Exception:
                        driver.execute_script("arguments[0].click();", more_button)
                    time.sleep(2.0)
                    html = driver.page_source
                    for item in extract_teacher_links_from_html(html):
                        discovered.add(item)
                except Exception:
                    break

            if not current:
                dump_discovery_html(search_url, driver.page_source)

        return sorted(discovered)
    finally:
        driver.quit()


def write_discovered_urls(urls: List[str]) -> None:
    SAVE_DIR.mkdir(parents=True, exist_ok=True)
    DISCOVER_OUTPUT_FILE.write_text("\n".join(urls) + ("\n" if urls else ""), encoding="utf-8")


def parse_name(soup: BeautifulSoup) -> str:
    selectors = [".userBaseName", ".teacher-introduction span", "h1", "title"]
    for selector in selectors:
        element = soup.select_one(selector)
        if not element:
            continue
        text = clean_text(element.get_text(" ", strip=True))
        text = re.sub(r"浙江大学|个人主页|主页|https?://\S+", "", text).strip()
        match = re.search(r"[\u4e00-\u9fa5]{2,10}", text)
        if match:
            return match.group(0)
    return ""


def parse_email(soup: BeautifulSoup) -> str:
    mail = soup.select_one("li.email")
    if mail:
        text = clean_text(mail.get_text(" ", strip=True))
        match = re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", text)
        if match:
            return match.group(0)
    text = soup.get_text(" ", strip=True)
    match = re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", text)
    return match.group(0) if match else ""


def parse_research(soup: BeautifulSoup) -> List[str]:
    items: List[str] = []
    for item in soup.select("ul.second_research li, li.yjfx li"):
        text = clean_text(item.get_text(" ", strip=True)).replace("·", "").strip()
        if text and text not in items:
            items.append(text)
    return items


def parse_extra_info(soup: BeautifulSoup) -> Dict[str, str]:
    result = {
        "department": "",
        "job_title": "",
        "academic_title": "",
        "phone": "",
        "address": "",
        "updated_at": "",
        "visits": "",
        "links": "",
    }
    department = soup.select_one(".collegeName .textInformation")
    if department:
        result["department"] = clean_text(department.get_text(" ", strip=True))

    job_title = soup.select_one(".workPost .textInformation")
    if job_title:
        result["job_title"] = clean_text(job_title.get_text(" ", strip=True))

    academic_title = soup.select_one(".zc")
    if academic_title:
        result["academic_title"] = clean_text(academic_title.get_text(" ", strip=True).replace("|", " "))

    phone = soup.select_one("li.telephone")
    if phone:
        result["phone"] = clean_text(phone.get_text(" ", strip=True)).replace("电话", "", 1).strip(" ：:")

    address = soup.select_one("li.address")
    if address:
        result["address"] = clean_text(address.get_text(" ", strip=True)).replace("地址", "", 1).strip(" ：:")

    amounts = [clean_text(item.get_text(" ", strip=True)) for item in soup.select(".amount")]
    for item in amounts:
        if "更新时间" in item:
            result["updated_at"] = item.replace("更新时间", "").strip(" ：:")
        elif "总访问量" in item:
            result["visits"] = item.replace("总访问量", "").strip(" ：:")

    links = []
    for anchor in soup.select(".links a[href]"):
        text = clean_text(anchor.get_text(" ", strip=True))
        href = anchor.get("href", "").strip()
        if text and href:
            links.append(f"{text}: {href}")
    if links:
        result["links"] = "\n".join(links)
    return result


def parse_image_url(soup: BeautifulSoup, page_url: str) -> str:
    for selector in (".personal_img img", ".teacher-image img", ".person-left img"):
        image = soup.select_one(selector)
        if image and image.get("src"):
            return urljoin(page_url, image["src"].strip())
    return ""


def parse_api_context(html: str) -> Dict[str, str]:
    context = {"site_path": "", "api_column": "", "page_uid": ""}
    for key in context:
        if key == "site_path":
            match = re.search(r'var\s+site_path\s*=\s*"([^"]+)"', html)
        elif key == "api_column":
            match = re.search(r'var\s+apiColumn\s*=\s*"([^"]+)"', html)
        else:
            match = re.search(r"var\s+pageUid\s*=\s*'([^']+)'", html)
        if match:
            context[key] = match.group(1)
    return context


def parse_tab_ids(soup: BeautifulSoup) -> List[Tuple[str, str]]:
    tabs: List[Tuple[str, str]] = []
    for item in soup.select("#tab_nav li"):
        column_id = (item.get("col") or "").strip()
        title = clean_text(item.get_text(" ", strip=True))
        if column_id and title:
            tabs.append((title, column_id))
    return tabs


def html_fragment_to_text(html: str) -> str:
    if not html:
        return "未找到"

    normalized = html
    normalized = re.sub(r"(?i)<br\s*/?>", "\n", normalized)
    normalized = re.sub(r"(?i)</(p|div|section|article|table|tr|ul|ol|h[1-6])>", "\n\n", normalized)
    normalized = re.sub(r"(?i)</li>", "\n", normalized)
    fragment_soup = BeautifulSoup(normalized, "lxml")

    lines: List[str] = []
    for item in fragment_soup.stripped_strings:
        text = clean_text(str(item))
        if not text:
            continue
        if lines and len(text) <= 3 and re.fullmatch(r"[\u4e00-\u9fa5A-Za-z0-9（）()：:]+", text):
            lines[-1] = f"{lines[-1]}{text}"
        else:
            lines.append(text)

    merged: List[str] = []
    for line in lines:
        if merged and not re.search(r"[。；;：:]$", merged[-1]) and len(line) <= 8 and re.fullmatch(r"[\u4e00-\u9fa5A-Za-z0-9（）()：:]+", line):
            merged[-1] = f"{merged[-1]} {line}"
        else:
            merged.append(line)

    return "\n".join(merged) if merged else "未找到"


def fetch_tab_content(base_url: str, api_context: Dict[str, str], column_id: str) -> str:
    if not api_context["site_path"] or not api_context["api_column"] or not api_context["page_uid"]:
        return "未找到"

    api_url = (
        f"{urljoin(base_url, api_context['site_path'])}{api_context['api_column']}"
        f"&column_id={column_id}&pageUid={api_context['page_uid']}&type=1"
    )
    response = SESSION.get(api_url, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    if "温馨提示：请验证以继续访问" in response.text or "Access denied!" in response.text:
        return "（该栏目被反爬拦截，未能获取）"
    data = response.json()
    content = data.get("data", {}).get("content", "")
    return html_fragment_to_text(content)


def build_visible_page_section(info: Dict[str, object]) -> str:
    lines: List[str] = []
    if info.get("phone"):
        lines.append(f"电话: {info['phone']}")
    if info.get("address"):
        lines.append(f"地址: {info['address']}")
    if info.get("updated_at"):
        lines.append(f"更新时间: {info['updated_at']}")
    if info.get("visits"):
        lines.append(f"总访问量: {info['visits']}")
    if info.get("links"):
        lines.append("链接:")
        lines.extend(str(info["links"]).splitlines())
    return "\n".join(lines) if lines else ""


def choose_image_extension(image_url: str, response: requests.Response) -> str:
    path = urlparse(image_url).path.lower()
    for ext in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
        if path.endswith(ext):
            return ".jpg" if ext == ".jpeg" else ext
    content_type = response.headers.get("Content-Type", "").lower()
    if "png" in content_type:
        return ".png"
    if "webp" in content_type:
        return ".webp"
    if "gif" in content_type:
        return ".gif"
    return ".jpg"


def download_image(image_url: str, target_dir: Path) -> str:
    if not image_url:
        return ""
    response = SESSION.get(image_url, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    extension = choose_image_extension(image_url, response)
    image_path = target_dir / f"image{extension}"
    image_path.write_bytes(response.content)
    return image_path.name


def detect_failures(info: Dict[str, object]) -> List[str]:
    failures: List[str] = []
    if info.get("name") == "未找到":
        failures.append("姓名未找到")
    sections = info.get("sections", {})
    if sections and all(content in {"未找到", "", None} for content in sections.values()):
        failures.append("全部栏目为空")
    return failures


def append_error_log(url: str, teacher_name: str, failures: List[str]) -> None:
    SAVE_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{timestamp}] 姓名: {teacher_name} | URL: {url} | 失败项: {', '.join(failures)}\n"
    with ERROR_LOG_FILE.open("a", encoding="utf-8") as handle:
        handle.write(line)


def write_markdown(info: Dict[str, object], teacher_dir: Path, source_url: str) -> Path:
    image_filename = ""
    image_url = info.get("image_url", "")
    if image_url:
        try:
            image_filename = download_image(str(image_url), teacher_dir)
        except Exception:
            image_filename = ""

    display_name = str(info.get("name") or "未找到")
    lines: List[str] = [f"# {markdown_escape(display_name)}", ""]
    lines.append(f"- 姓名: {markdown_escape(display_name)}")
    if info.get("department"):
        lines.append(f"- 单位: {markdown_escape(str(info['department']))}")
    if info.get("job_title"):
        lines.append(f"- 职务: {markdown_escape(str(info['job_title']))}")
    if info.get("academic_title"):
        lines.append(f"- 职称: {markdown_escape(str(info['academic_title']))}")
    lines.append(f"- 邮箱: {markdown_escape(str(info.get('email') or '未找到'))}")
    if info.get("phone"):
        lines.append(f"- 电话: {markdown_escape(str(info['phone']))}")
    if info.get("address"):
        lines.append(f"- 地址: {markdown_escape(str(info['address']))}")
    if info.get("updated_at"):
        lines.append(f"- 更新时间: {markdown_escape(str(info['updated_at']))}")
    if info.get("visits"):
        lines.append(f"- 总访问量: {markdown_escape(str(info['visits']))}")
    lines.append(f"- 来源: {source_url}")
    lines.append(f"- 照片: {image_filename if image_filename else '未找到'}")
    lines.append("")

    lines.append("## 研究方向")
    lines.append("")
    research = info.get("research") or []
    if research:
        for item in research:
            lines.append(f"- {markdown_escape(str(item))}")
    else:
        lines.append("- 未找到")
    lines.append("")

    lines.append("## 页面内容")
    lines.append("")
    for title, content in info.get("sections", {}).items():
        lines.append(f"### {markdown_escape(str(title))}")
        lines.append("")
        lines.append(str(content) if content else "未找到")
        lines.append("")

    markdown_path = teacher_dir / "basics.md"
    markdown_path.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
    return markdown_path


def get_teacher_info(url: str) -> Dict[str, object]:
    html = fetch_html(url)
    soup = BeautifulSoup(html, "lxml")
    api_context = parse_api_context(html)
    tabs = parse_tab_ids(soup)
    sections: Dict[str, str] = {}

    for title, column_id in tabs:
        try:
            sections[title] = fetch_tab_content(url, api_context, column_id)
        except Exception:
            sections[title] = "未找到"

    if not sections:
        body = soup.select_one(".jbxx")
        sections["全部内容"] = clean_text(body.get_text("\n", strip=True)) if body else "未找到"

    info = {
        "name": parse_name(soup) or "未找到",
        "email": parse_email(soup) or "未找到",
        "research": parse_research(soup),
        "sections": sections,
        "image_url": parse_image_url(soup, url),
    }
    info.update(parse_extra_info(soup))
    visible_section = build_visible_page_section(info)
    if visible_section:
        info["sections"]["主页可见信息"] = visible_section
    return info


def run() -> None:
    discover_urls = get_discover_urls()
    if discover_urls:
        found_urls = discover_teacher_urls(discover_urls)
        write_discovered_urls(found_urls)
        print(f"已发现 {len(found_urls)} 个老师主页链接: {DISCOVER_OUTPUT_FILE}", flush=True)
        if not get_urls():
            return

    urls = get_urls()
    if not urls:
        print(f"未找到 URL 输入。请创建 {URLS_FILE} 或设置环境变量 ZJU_URLS。")
        return

    SAVE_DIR.mkdir(parents=True, exist_ok=True)
    for url in urls:
        print(f"正在处理: {url}", flush=True)
        last_error = None
        for attempt in range(1, RETRY_EACH_URL + 2):
            try:
                info = get_teacher_info(url)
                teacher_name = sanitize_path_name(str(info.get("name") or "teacher"))
                teacher_dir = SAVE_DIR / teacher_name
                teacher_dir.mkdir(parents=True, exist_ok=True)
                markdown_path = write_markdown(info, teacher_dir, url)

                failures = detect_failures(info)
                if failures:
                    append_error_log(url, str(info.get("name", "未知")), failures)
                    print(f"部分字段抓取不完整: {', '.join(failures)}", flush=True)

                print(f"已保存: {markdown_path}", flush=True)
                break
            except Exception as exc:
                last_error = exc
                print(f"第 {attempt} 次抓取失败: {exc}", flush=True)
                time.sleep(1.5 + attempt)
        else:
            print(f"放弃处理: {url}，最后错误: {last_error}", flush=True)


if __name__ == "__main__":
    run()
