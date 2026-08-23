// ============================================================================
// cs2cnloc.cpp —— CS2 Workshop Tools 汉化 DLL
// ----------------------------------------------------------------------------
// 思路：
//   1) DIE 已确认所有 Workshop Tools DLL 都使用 Qt 5.x（MSVC2019 x64 编译）。
//   2) 本 DLL 被 CreateRemoteThread 注入到 cs2.exe 后：
//        - 加载同目录下的 translation.json（用户填好 translation 字段即可）
//        - 用 MinHook Hook 3 类入口：
//          a) QString::toUtf8() / toStdWString() —— 返回时如果匹配字典就替换
//          b) QPainter::drawText(...) 重载 —— 画之前先转译
//          c) Win32 的 ExtTextOutW / TextOutW / DrawTextW —— 兜底（非 Qt 窗口）
//   3) 为了避免 Hook 太早崩，DllMain 只创建一个线程，延迟 2 秒后再执行安装。
//
// 编译：见同目录 build.bat （需要 Visual Studio 2019/2022 x64 工具链 + cmake）
// ============================================================================

#ifndef _WIN32
#error "This project only builds for Windows."
#endif

#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <psapi.h>

// MSVC 链接器提供的伪符号，用于获取当前模块基址
extern "C" IMAGE_DOS_HEADER __ImageBase;

#include <atomic>
#include <chrono>
#include <codecvt>
#include <fstream>
#include <mutex>
#include <shared_mutex>
#include <string>
#include <thread>
#include <unordered_map>

// ============================================================================
// 极简 JSON 解析：
//   支持两种顶层格式（同时兼容旧 translation.json）：
//     A. {"英文": "中文", ... }                         ← 新：per-DLL 扁平表
//     B. {"英文": {"translation": "中文", ...}, ... }   ← 旧 translation_template 格式
// ============================================================================
struct Dict
{
    std::unordered_map<std::wstring, std::wstring> w; // wide key -> wide val
    std::unordered_map<std::string, std::wstring> u8; // utf8 key -> wide val
    size_t size() const { return w.size(); }
};

// 模块名（大小写不敏感 stem，如 hammer、cs2_workshop_manager）到字典
static std::unordered_map<std::wstring, Dict> g_mods;
// common.json 是公共兜底，优先级最低
static Dict g_common;
// 旧的单文件翻译表（为了兼容老流程，优先级 < per-DLL 但 > common）
static Dict g_legacy;

static std::shared_mutex g_dict_mu;

static std::wstring u8_to_wide(const std::string &s)
{
    if (s.empty())
        return {};
    int n = MultiByteToWideChar(CP_UTF8, 0, s.data(), (int)s.size(), nullptr, 0);
    if (n <= 0)
        return {};
    std::wstring out(n, 0);
    MultiByteToWideChar(CP_UTF8, 0, s.data(), (int)s.size(), &out[0], n);
    return out;
}
static std::string wide_to_u8(const std::wstring &w)
{
    if (w.empty())
        return {};
    int n = WideCharToMultiByte(CP_UTF8, 0, w.data(), (int)w.size(), nullptr, 0, nullptr, nullptr);
    if (n <= 0)
        return {};
    std::string out(n, 0);
    WideCharToMultiByte(CP_UTF8, 0, w.data(), (int)w.size(), &out[0], n, nullptr, nullptr);
    return out;
}

// 跳过空白
static const char *skip_ws(const char *p, const char *end)
{
    while (p < end && (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n'))
        ++p;
    return p;
}
static std::string read_json_str(const char *&p, const char *end)
{
    std::string out;
    if (p >= end || *p != '"')
        return out;
    ++p;
    while (p < end)
    {
        char c = *p++;
        if (c == '"')
            return out;
        if (c == '\\' && p < end)
        {
            char e = *p++;
            switch (e)
            {
            case '"':
                out += '"';
                break;
            case '\\':
                out += '\\';
                break;
            case '/':
                out += '/';
                break;
            case 'b':
                out += '\b';
                break;
            case 'f':
                out += '\f';
                break;
            case 'n':
                out += '\n';
                break;
            case 'r':
                out += '\r';
                break;
            case 't':
                out += '\t';
                break;
            case 'u':
            {
                if (end - p < 4)
                    return out;
                unsigned v = 0;
                for (int i = 0; i < 4; ++i)
                {
                    char h = p[i];
                    v <<= 4;
                    if (h >= '0' && h <= '9')
                        v |= (h - '0');
                    else if (h >= 'a' && h <= 'f')
                        v |= (h - 'a' + 10);
                    else if (h >= 'A' && h <= 'F')
                        v |= (h - 'A' + 10);
                }
                p += 4;
                if (v < 0x80)
                    out += (char)v;
                else if (v < 0x800)
                {
                    out += (char)(0xC0 | (v >> 6));
                    out += (char)(0x80 | (v & 0x3F));
                }
                else
                {
                    out += (char)(0xE0 | (v >> 12));
                    out += (char)(0x80 | ((v >> 6) & 0x3F));
                    out += (char)(0x80 | (v & 0x3F));
                }
                break;
            }
            default:
                out += e;
            }
        }
        else
            out += c;
    }
    return out;
}

static void ParseDictInto(const std::string &content, Dict &out)
{
    const char *p = content.data();
    const char *end = p + content.size();
    p = skip_ws(p, end);
    if (p >= end || *p != '{')
        return;
    ++p;
    while (true)
    {
        p = skip_ws(p, end);
        if (p >= end)
            break;
        if (*p == '}')
        {
            ++p;
            break;
        }
        if (*p == ',')
        {
            ++p;
            continue;
        }
        std::string key = read_json_str(p, end);
        p = skip_ws(p, end);
        if (p >= end || *p != ':')
            return;
        ++p;
        p = skip_ws(p, end);
        if (p >= end)
            return;
        std::string val;
        if (*p == '{')
        {
            ++p;
            while (p < end)
            {
                p = skip_ws(p, end);
                if (*p == '}')
                {
                    ++p;
                    break;
                }
                if (*p == ',')
                {
                    ++p;
                    continue;
                }
                std::string k2 = read_json_str(p, end);
                p = skip_ws(p, end);
                if (p < end && *p == ':')
                {
                    ++p;
                    p = skip_ws(p, end);
                }
                if (k2 == "translation")
                    val = read_json_str(p, end);
                else
                {
                    if (p < end && *p == '"')
                        read_json_str(p, end);
                    else
                    {
                        int depth = 0;
                        while (p < end)
                        {
                            if (*p == '{' || *p == '[')
                                depth++;
                            else if (*p == '}' || *p == ']')
                            {
                                if (!depth--)
                                    break;
                                --depth;
                            }
                            else if ((*p == ',' || *p == '}') && depth == 0)
                                break;
                            ++p;
                        }
                    }
                }
            }
        }
        else
        {
            val = read_json_str(p, end);
        }
        if (!key.empty() && !val.empty())
        {
            out.w.emplace(u8_to_wide(key), u8_to_wide(val));
            out.u8.emplace(std::move(key), u8_to_wide(val));
        }
        p = skip_ws(p, end);
    }
}

static bool LoadFile(const wchar_t *path, std::string &content)
{
    std::ifstream fi(path, std::ios::binary);
    if (!fi)
        return false;
    content.assign((std::istreambuf_iterator<char>(fi)), std::istreambuf_iterator<char>());
    return true;
}

// 把 "Hammer.dll" 统一成小写 stem "hammer"
static std::wstring StemLower(const std::wstring &name)
{
    std::wstring n = name;
    auto dot = n.rfind(L'.');
    if (dot != std::wstring::npos)
        n.resize(dot);
    for (auto &c : n)
        c = (wchar_t)towlower(c);
    return n;
}

static Dict *FindModDict(const std::wstring &stemLower)
{
    auto it = g_mods.find(stemLower);
    return it == g_mods.end() ? nullptr : &it->second;
}

// 通过返回地址（调用者 IP）判断调用方在哪个已加载模块里
static Dict *ModDictByReturnAddress(void *retAddr)
{
    HMODULE hMod = nullptr;
    // GetModuleHandleEx 配合 GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS 拿到调用方模块
    if (!GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS |
                                GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                            (LPCWSTR)retAddr, &hMod) ||
        !hMod)
        return nullptr;
    wchar_t name[MAX_PATH] = {};
    if (!GetModuleBaseNameW(GetCurrentProcess(), hMod, name, _countof(name)))
        return nullptr;
    return FindModDict(StemLower(name));
}

// Load all JSON files under <dir>\\translations\\  (<stem>.json + common.json)
// 以及 <dir>\\translation.json (legacy flat 表)
static size_t LoadAllTranslations(const std::wstring &dir)
{
    std::wstring tdir = dir + L"translations\\";
    size_t total = 0;
    WIN32_FIND_DATAW fd{};
    std::wstring pattern = tdir + L"*.json";
    HANDLE hFind = FindFirstFileW(pattern.c_str(), &fd);
    if (hFind != INVALID_HANDLE_VALUE)
    {
        do
        {
            std::wstring fn = fd.cFileName;
            std::wstring path = tdir + fn;
            std::string raw;
            if (!LoadFile(path.c_str(), raw))
                continue;
            Dict d;
            ParseDictInto(raw, d);
            std::wstring stem = StemLower(fn); // e.g. L"hammer", L"common"
            {
                std::unique_lock<std::shared_mutex> lk(g_dict_mu);
                if (stem == L"common")
                {
                    g_common = std::move(d);
                    total += g_common.size();
                }
                else
                {
                    total += d.size();
                    g_mods[stem] = std::move(d);
                }
            }
        } while (FindNextFileW(hFind, &fd));
        FindClose(hFind);
    }

    // legacy: translation.json 单文件表（只在 translations 没有时当作兼容 fallback）
    std::wstring legacy = dir + L"translation.json";
    std::string raw;
    if (LoadFile(legacy.c_str(), raw))
    {
        Dict d;
        ParseDictInto(raw, d);
        std::unique_lock<std::shared_mutex> lk(g_dict_mu);
        g_legacy = std::move(d);
        total += g_legacy.size();
    }
    return total;
}

// 翻译查找（关键顺序：**每个 DLL 独立表优先，严格避免「A DLL 的短 key 替换掉 B DLL 的长文本前缀」**）
// ----------------------------------------------------------------------------------
// 查找顺序（命中即刻返回；value 必须非空才生效；空 value → 视为没翻译 → 保留原文）：
//
//   1. caller 模块字典（<retAddr 所在 DLL>.json）
//        - 只有当前 DLL 填了才会命中，避免「hammer 的 "Open" 被 hammer 外的未翻译
//          长句前缀误命中」—— 因为跨模块的扫描已经被放在最后。
//   2. common.json （跨 DLL 公共短句）
//        - 这里故意放在 LEGACY 之前，因为 common 是「被你明确指定为公共的句子」。
//   3. translation.json (legacy 单文件，兼容老流程)
//   4. 其它模块字典（兜底：你在翻译时没把公共句 lift 到 common，也没给当前 DLL 填）
//        - 只有在前 3 层都空时才扫。顺序按 g_mods.size() 遍历，但 key 仍然是 exact match，
//          因为是 std::unordered_map::find O(1) 精确匹配，不会发生「短前缀覆盖长句」。
//
// 安全假设备注：
//   - 所有 JSON 在 pack_translations.py 阶段已经**剔除空 value**，所以字典里不会存在
//     "":"" 或 "Open": "" 这种条目，不会把界面清空。
//   - pack_translations.py 输出 JSON 时，又按 len(key) 降序写入，给人工 diff 时更直观——
//     但 C++ 侧用的是 unordered_map 精确哈希查找，「短 key 覆盖长 key」在设计上本就不可能发生。
//   - 如果未来要改成 Trie / 子串匹配，必须先查最长 key；当前实现不需要担心。
//
// 全不命中：返回 nullptr，调用方**保留原文**
static const wchar_t *TranslateW(const wchar_t *s, void *retAddr = nullptr)
{
    if (!s || !*s)
        return nullptr; // nullptr = "不用换"
    std::shared_lock<std::shared_mutex> lk(g_dict_mu);
    // 快速长度预检查：长句不可能被任何短 key 精确匹配（多一层保险，虽然 unordered_map 本来就保证 exact）
    const size_t klen = wcslen(s);
    std::wstring key; // 延迟构造（下面才用）

    // 1) caller 模块 —— 只查当前 DLL 的独立表
    if (retAddr)
    {
        Dict *d = ModDictByReturnAddress(retAddr);
        if (d && !d->w.empty())
        {
            key.assign(s, klen);
            auto it = d->w.find(key);
            if (it != d->w.end() && !it->second.empty())
                return it->second.c_str();
        }
    }

    // 2) common 公共兜底 —— 你明确指定过是公共句的那些
    if (!g_common.w.empty())
    {
        if (key.empty())
            key.assign(s, klen);
        auto it = g_common.w.find(key);
        if (it != g_common.w.end() && !it->second.empty())
            return it->second.c_str();
    }

    // 3) legacy translation.json（单文件兼容，第二优先级）
    if (!g_legacy.w.empty())
    {
        if (key.empty())
            key.assign(s, klen);
        auto it = g_legacy.w.find(key);
        if (it != g_legacy.w.end() && !it->second.empty())
            return it->second.c_str();
    }

    // 4) 其它模块 —— 最后兜底；本来应进 common 但你没合并的句子
    if (!g_mods.empty())
    {
        if (key.empty())
            key.assign(s, klen);
        for (auto &kv : g_mods)
        {
            Dict &md = kv.second;
            if (md.w.empty())
                continue;
            auto it = md.w.find(key);
            if (it != md.w.end() && !it->second.empty())
                return it->second.c_str();
        }
    }

    return nullptr; // 没有任何非空翻译 → 保留原文（调用方必须处理）
}

// ============================================================================
// 「收集模式」：
//   如果同目录存在 .collect 文件（或命令行参数 --collect，这里用文件开关），
//   就把每次 Hook 看到的原文（英文）按分类追加到 JSON Lines 日志：
//       collected_texts.jsonl        —— JSON Lines，一行一条 {cat, text, ts}
//   collect_text.py 会把多份 jsonl 合并 + 去重 + 排序生成 runtime_template.json
// ============================================================================
static bool g_collect = false;
static HANDLE g_collect_f = INVALID_HANDLE_VALUE;
static std::mutex g_collect_mu;

// 判断“部署目录里是否已有非空翻译”。翻译表为空 / 不存在 → 认为还没有人工翻译，
// 自动进入收集模式，把 Hook 看到的全部文本写到 collected_texts.jsonl 供 collect_text.py 反哺。
static bool DirHasRealTranslations(const std::wstring &dir)
{
    std::wstring tdir = dir + L"translations\\";
    WIN32_FIND_DATAW fd{};
    HANDLE h = FindFirstFileW((tdir + L"*.json").c_str(), &fd);
    if (h == INVALID_HANDLE_VALUE)
        return false; // 无 translations/*.json → 没有可查表，进入收集
    bool hasContent = false;
    do
    {
        std::wstring fn = fd.cFileName;
        if (fn == L"common.json" || fn.length() < 5)
            continue;
        std::wstring path = tdir + fn;
        std::string raw;
        std::ifstream fi(path.c_str(), std::ios::binary);
        if (fi)
            raw.assign((std::istreambuf_iterator<char>(fi)), std::istreambuf_iterator<char>());
        // 粗略：有至少一个「非空」JSON 字符串值("xx": "内容")才算有实际译文；
        // 空值/空表("key": "", 或 {})不进入收集开关判断。做字节级子串匹配即可。
        // 命中 `: "` 且其后不是引号闭合 → 说明有个非空字符串值。
        std::string::size_type colon = 0;
        while ((colon = raw.find(": \"", colon)) != std::string::npos)
        {
            // 冒号后是 `"` 且再往后不是另一个 `"`（即非空字符串）
            if (colon + 3 < raw.size() && raw[colon + 3] != '\"')
            {
                hasContent = true;
                break;
            }
            colon += 3;
        }
        if (hasContent)
            break;
    } while (FindNextFileW(h, &fd));
    FindClose(h);
    return hasContent;
}

static void InitCollect(const std::wstring &dir)
{
    std::wstring flag = dir + L".collect";
    WIN32_FIND_DATAW fd;
    HANDLE h = FindFirstFileW(flag.c_str(), &fd);
    if (h != INVALID_HANDLE_VALUE)
    {
        FindClose(h);
        g_collect = true;
    }
    else if (!DirHasRealTranslations(dir))
    {
        // 部署目录没有真正的人工译文（translations/*.json 为空或不存在）→ 进入收集模式
        g_collect = true;
    }

    if (g_collect)
    {
        std::wstring path = dir + L"collected_texts.jsonl";
        g_collect_f = CreateFileW(path.c_str(), FILE_APPEND_DATA,
                                  FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr,
                                  OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    }
}

static bool CollectFilter(const std::wstring &s)
{
    if (s.size() < 2)
        return false;
    size_t letters = 0;
    for (wchar_t c : s)
        if (iswalpha(c))
            ++letters;
    if (letters < 2)
        return false;
    // 排除明显非 UI：纯数字/时间 (12:34) / 纯 16 进制 / C++ mangled
    if (s.find(L"@@") != std::wstring::npos)
        return false;
    if (s.size() >= 2 && s[0] == L'?')
        return false;
    // 排除 control chars（除了常见空白）
    for (wchar_t c : s)
        if (c < 0x20 && c != L'\t' && c != L'\n' && c != L'\r')
            return false;
    return true;
}

static void CollectPush(const wchar_t *category, const wchar_t *s, int cch = -1,
                        int x = 0, int y = 0, int w = 0, int h = 0)
{
    if (!g_collect || g_collect_f == INVALID_HANDLE_VALUE || !s || !*s)
        return;
    std::wstring txt = (cch < 0) ? std::wstring(s) : std::wstring(s, (size_t)cch);
    // 不再过滤：收集所有文本（含单个/单次文本）

    // JSON 转义（最小：\ " \r \n \t）
    std::wstring esc;
    esc.reserve(txt.size() + 8);
    for (wchar_t ch : txt)
    {
        switch (ch)
        {
        case L'\\':
            esc += L"\\\\";
            break;
        case L'"':
            esc += L"\\\"";
            break;
        case L'\r':
            esc += L"\\r";
            break;
        case L'\n':
            esc += L"\\n";
            break;
        case L'\t':
            esc += L"\\t";
            break;
        default:
            if (ch < 0x20)
            {
                wchar_t buf[8];
                swprintf_s(buf, L"\\u%04X", (unsigned)ch);
                esc += buf;
            }
            else
                esc += ch;
        }
    }
    wchar_t ts[24];
    ULONGLONG ms = GetTickCount64();
    swprintf_s(ts, L"%llu", (unsigned long long)ms);

    // 一整行用 UTF-16LE 写，collect_text.py 会按 UTF-16LE 读
    std::wstring line;
    line += L"{\"cat\":\"";
    line += category;
    line += L"\",\"t\":\"";
    line += esc;
    line += L"\",\"ms\":";
    line += ts;
    if (x || y || w || h)
    {
        wchar_t pos[64];
        swprintf_s(pos, L",\"x\":%d,\"y\":%d,\"w\":%d,\"h\":%d", x, y, w, h);
        line += pos;
    }
    line += L"}\r\n";

    std::lock_guard<std::mutex> lk(g_collect_mu);
    DWORD wr = 0;
    WriteFile(g_collect_f, line.data(), (DWORD)(line.size() * sizeof(wchar_t)), &wr, nullptr);
    FlushFileBuffers(g_collect_f);
}

// ============================================================================
// MinHook 头 + lib 由 build.bat 下载。
// ============================================================================
#include "MinHook.h"

static thread_local int t_reentry = 0;

// 前向声明 (Log 定义在后面 GDI 段)
static void Log(const wchar_t *fmt, ...);

// ============================================================================
// Qt5 QPainter::drawText Hooks
// ============================================================================
// CS2 Workshop Tools 用 Qt5 渲染 UI 文本，Qt5 走 DirectWrite/HarfBuzz，
// 完全绕过 GDI 的 ExtTextOutW/TextOutW/DrawTextW。
// 我们直接 Hook Qt5Gui.dll 导出的 8 个 QPainter::drawText 重载，
// 在调用前替换 QString 的内部数据指针，调用后恢复。

// Qt5 内部: QArrayData (QString 的数据头, 24 bytes on x64)
struct QArrayData
{
    int ref;          // RefCount (atomic int)
    int size;         // 字符串长度 (UTF-16 code units)
    unsigned alloc;   // 分配容量 (含 bitfield, 当 uint 用)
    unsigned pad;     // 对齐填充
    ptrdiff_t offset; // 从头到文本数据的偏移 (通常 = 24)
};
static_assert(sizeof(QArrayData) == 24, "QArrayData must be 24 bytes on x64");

// QString 在内存里就是一个 QArrayData* 指针 (8 bytes)
// 文本数据在 (char*)d + d->offset, UTF-16 编码

static std::atomic<long long> g_qtCalls{0};
static std::atomic<long long> g_qtHits{0};
static std::atomic<long long> g_qtMisses{0};
static std::atomic<int> g_missLogged{0};
static const int MAX_MISS_LOG = 50;

static QArrayData *QStrTranslate(void *qstr, void *retAddr,
                                 int cx = 0, int cy = 0, int cw = 0, int ch = 0)
{
    QArrayData **ppD = (QArrayData **)qstr;
    QArrayData *d = *ppD;
    if (!d || d->size <= 0)
        return nullptr;
    const wchar_t *text = (const wchar_t *)((const char *)d + d->offset);
    std::wstring tmp(text, d->size);
    CollectPush(L"qt5", tmp.c_str(), (int)tmp.size(), cx, cy, cw, ch);
    ++g_qtCalls;
    const wchar_t *repl = TranslateW(tmp.c_str(), retAddr);
    if (!repl)
    {
        ++g_qtMisses;
        int logged = g_missLogged.fetch_add(1);
        if (logged < MAX_MISS_LOG)
        {
            wchar_t buf[200];
            int n = d->size < 150 ? d->size : 150;
            wcsncpy_s(buf, text, n);
            buf[n] = 0;
            Log(L"[cs2cnloc] miss(%d): '%ls' len=%d", logged + 1, buf, d->size);
        }
        return nullptr;
    }
    ++g_qtHits;
    // 分配新的 QArrayData + 文本
    int newLen = (int)wcslen(repl);
    size_t sz = sizeof(QArrayData) + (newLen + 1) * sizeof(wchar_t);
    QArrayData *newD = (QArrayData *)malloc(sz);
    if (!newD)
        return nullptr;
    newD->ref = 1;
    newD->size = newLen;
    newD->alloc = (unsigned)(newLen + 1);
    newD->pad = 0;
    newD->offset = sizeof(QArrayData);
    wchar_t *p = (wchar_t *)((char *)newD + newD->offset);
    memcpy(p, repl, newLen * sizeof(wchar_t));
    p[newLen] = 0;
    // 交换
    QArrayData *oldD = *ppD;
    *ppD = newD;
    return oldD;
}

static void QStrRestore(void *qstr, QArrayData *oldD)
{
    if (!oldD)
        return;
    QArrayData **ppD = (QArrayData **)qstr;
    free(*ppD);
    *ppD = oldD;
}

// --- 8 个 QPainter::drawText 重载的 Hook ---
// x64 calling convention: rcx=this, rdx=param1, r8=param2, r9=param3, stack=...

// 1. drawText(QPoint, QString)        r8=QString*
typedef void (*Fn_dt1)(void *, long long, const void *);
static Fn_dt1 o_dt1 = nullptr;
static void hk_dt1(void *self, long long p1, const void *qstr)
{
    if (t_reentry)
    {
        o_dt1(self, p1, qstr);
        return;
    }
    ++t_reentry;
    // QPoint(int x, int y) packed in 8 bytes
    unsigned long long up = (unsigned long long)p1;
    int cx = (int)(up & 0xFFFFFFFF), cy = (int)(up >> 32);
    QArrayData *old = QStrTranslate((void *)qstr, _ReturnAddress(), cx, cy);
    o_dt1(self, p1, qstr);
    QStrRestore((void *)qstr, old);
    --t_reentry;
}

// 2. drawText(QPointF, QString)        r8=QString*
typedef void (*Fn_dt2)(void *, const void *, const void *);
static Fn_dt2 o_dt2 = nullptr;
static void hk_dt2(void *self, const void *p1, const void *qstr)
{
    if (t_reentry)
    {
        o_dt2(self, p1, qstr);
        return;
    }
    ++t_reentry;
    // QPointF*(double x, double y)
    int cx = 0, cy = 0;
    if (p1)
    {
        const double *pd = (const double *)p1;
        cx = (int)pd[0];
        cy = (int)pd[1];
    }
    QArrayData *old = QStrTranslate((void *)qstr, _ReturnAddress(), cx, cy);
    o_dt2(self, p1, qstr);
    QStrRestore((void *)qstr, old);
    --t_reentry;
}

// 3. drawText(QPointF, QString, int, int)    r8=QString*
typedef void (*Fn_dt3)(void *, const void *, const void *, int, int);
static Fn_dt3 o_dt3 = nullptr;
static void hk_dt3(void *self, const void *p1, const void *qstr, int a, int b)
{
    if (t_reentry)
    {
        o_dt3(self, p1, qstr, a, b);
        return;
    }
    ++t_reentry;
    int cx = 0, cy = 0;
    if (p1)
    {
        const double *pd = (const double *)p1;
        cx = (int)pd[0];
        cy = (int)pd[1];
    }
    QArrayData *old = QStrTranslate((void *)qstr, _ReturnAddress(), cx, cy);
    o_dt3(self, p1, qstr, a, b);
    QStrRestore((void *)qstr, old);
    --t_reentry;
}

// 4. drawText(QRect, int, QString, QRect*)    r9=QString*
typedef void (*Fn_dt4)(void *, const void *, int, const void *, void *);
static Fn_dt4 o_dt4 = nullptr;
static void hk_dt4(void *self, const void *p1, int a, const void *qstr, void *r)
{
    if (t_reentry)
    {
        o_dt4(self, p1, a, qstr, r);
        return;
    }
    ++t_reentry;
    // QRect*(int x, y, w, h)
    int cx = 0, cy = 0, cw = 0, ch = 0;
    if (p1)
    {
        const int *pi = (const int *)p1;
        cx = pi[0];
        cy = pi[1];
        cw = pi[2];
        ch = pi[3];
    }
    QArrayData *old = QStrTranslate((void *)qstr, _ReturnAddress(), cx, cy, cw, ch);
    o_dt4(self, p1, a, qstr, r);
    QStrRestore((void *)qstr, old);
    --t_reentry;
}

// 5. drawText(QRectF, QString, QTextOption)    r8=QString*
typedef void (*Fn_dt5)(void *, const void *, const void *, const void *);
static Fn_dt5 o_dt5 = nullptr;
static void hk_dt5(void *self, const void *p1, const void *qstr, const void *opt)
{
    if (t_reentry)
    {
        o_dt5(self, p1, qstr, opt);
        return;
    }
    ++t_reentry;
    // QRectF*(double x, y, w, h)
    int cx = 0, cy = 0, cw = 0, ch = 0;
    if (p1)
    {
        const double *pd = (const double *)p1;
        cx = (int)pd[0];
        cy = (int)pd[1];
        cw = (int)pd[2];
        ch = (int)pd[3];
    }
    QArrayData *old = QStrTranslate((void *)qstr, _ReturnAddress(), cx, cy, cw, ch);
    o_dt5(self, p1, qstr, opt);
    QStrRestore((void *)qstr, old);
    --t_reentry;
}

// 6. drawText(QRectF, int, QString, QRectF*)    r9=QString*
typedef void (*Fn_dt6)(void *, const void *, int, const void *, void *);
static Fn_dt6 o_dt6 = nullptr;
static void hk_dt6(void *self, const void *p1, int a, const void *qstr, void *r)
{
    if (t_reentry)
    {
        o_dt6(self, p1, a, qstr, r);
        return;
    }
    ++t_reentry;
    int cx = 0, cy = 0, cw = 0, ch = 0;
    if (p1)
    {
        const double *pd = (const double *)p1;
        cx = (int)pd[0];
        cy = (int)pd[1];
        cw = (int)pd[2];
        ch = (int)pd[3];
    }
    QArrayData *old = QStrTranslate((void *)qstr, _ReturnAddress(), cx, cy, cw, ch);
    o_dt6(self, p1, a, qstr, r);
    QStrRestore((void *)qstr, old);
    --t_reentry;
}

// 7. drawText(int, int, QString)    r9=QString*
typedef void (*Fn_dt7)(void *, int, int, const void *);
static Fn_dt7 o_dt7 = nullptr;
static void hk_dt7(void *self, int a, int b, const void *qstr)
{
    if (t_reentry)
    {
        o_dt7(self, a, b, qstr);
        return;
    }
    ++t_reentry;
    // drawText(int x, int y, QString)
    QArrayData *old = QStrTranslate((void *)qstr, _ReturnAddress(), a, b);
    o_dt7(self, a, b, qstr);
    QStrRestore((void *)qstr, old);
    --t_reentry;
}

// 8. drawText(int, int, int, int, int, QString, QRect*)    stack=QString*
typedef void (*Fn_dt8)(void *, int, int, int, int, int, const void *, void *);
static Fn_dt8 o_dt8 = nullptr;
static void hk_dt8(void *self, int a, int b, int c, int d, int e, const void *qstr, void *r)
{
    if (t_reentry)
    {
        o_dt8(self, a, b, c, d, e, qstr, r);
        return;
    }
    ++t_reentry;
    // drawText(int x, int y, int w, int h, int flags, QString, QRect*)
    QArrayData *old = QStrTranslate((void *)qstr, _ReturnAddress(), a, b, c, d);
    o_dt8(self, a, b, c, d, e, qstr, r);
    QStrRestore((void *)qstr, old);
    --t_reentry;
}

// ============================================================================
// QTextEngine::itemize() Hook — 在文本布局前永久替换文本
// ============================================================================
// itemize() 是 QTextEngine 的核心入口: 将文本切分为 script items
// 在 itemize() 之前替换 QString text → 布局/字形/渲染全链路都用中文
// 永久替换 (不恢复): ref=0x7FFFFFFF 防止析构释放, 每 unique 文本泄漏 ~200B
// QTextEngine 的第一个成员是 QString text (offset 0 = QArrayData*)

typedef void (*Fn_itemize)(const void *);
static Fn_itemize o_itemize = nullptr;

static void hk_itemize(const void *self)
{
    if (t_reentry)
    {
        o_itemize(self);
        return;
    }
    ++t_reentry;
    // QTextEngine* 的 offset 0 = QString text = QArrayData*
    QArrayData **ppD = (QArrayData **)self;
    QArrayData *d = *ppD;
    if (d && d->size > 0)
    {
        const wchar_t *text = (const wchar_t *)((const char *)d + d->offset);
        std::wstring tmp(text, d->size);
        CollectPush(L"itm", tmp.c_str(), (int)tmp.size());
        const wchar_t *repl = TranslateW(tmp.c_str(), _ReturnAddress());
        if (repl)
        {
            int newLen = (int)wcslen(repl);
            size_t sz = sizeof(QArrayData) + (newLen + 1) * sizeof(wchar_t);
            QArrayData *newD = (QArrayData *)malloc(sz);
            if (newD)
            {
                newD->ref = 0x7FFFFFFF; // 防止 QTextEngine 析构时释放
                newD->size = newLen;
                newD->alloc = (unsigned)(newLen + 1);
                newD->pad = 0;
                newD->offset = sizeof(QArrayData);
                wchar_t *p = (wchar_t *)((char *)newD + newD->offset);
                memcpy(p, repl, newLen * sizeof(wchar_t));
                p[newLen] = 0;
                *ppD = newD; // 永久替换 (不恢复)
            }
        }
    }
    --t_reentry;
    o_itemize(self);
}

// ============================================================================
// QPainter::drawStaticText() 收集 — QStaticText（高性能缓存绘制）不走 itemize
// ============================================================================
// Hamnder 的大列表/属性网格/日志面板等会用 QStaticText 缓存字形，直接调到
// drawStaticText(QRectF, const QStaticText&)，不经过 QTextEngine::itemize。
// 这里读取其 QString 原文并**收集**（替换需重建已缓存 layout，有崩溃风险，
// 故本 hook 只收集，翻译替换仍由 drawText/itemize 通路的其它表兜底）。
//
// QStaticText: offset 0 = QExplicitlySharedDataPointer<QStaticTextData> d
//             dataPtr = *(void**)st
//             QStaticTextData.text (QString) offset 0 = QArrayData*
// ============================================================================
typedef void (*Fn_drawStaticText)(const void *self, const void *rect, const void *st);
static Fn_drawStaticText o_drawStaticText = nullptr;

static void hk_drawStaticText(const void *self, const void *rect, const void *st)
{
    if (!t_reentry && st)
    {
        ++t_reentry;
        void *dataPtr = *(void **)st;              // QStaticText* -> QStaticTextData*
        if (dataPtr)
        {
            QArrayData *d = *(QArrayData **)dataPtr; // QStaticTextData.text(QString) -> QArrayData*
            if (d && d->size > 0)
            {
                const wchar_t *text = (const wchar_t *)((const char *)d + d->offset);
                CollectPush(L"qst", text, (int)d->size);
            }
        }
        --t_reentry;
    }
    o_drawStaticText(self, rect, st);
}

// ============================================================================
// QCoreApplication::translate() 收集 —— 最上游 Qt tr() 字符串出口
// ============================================================================
// Qt 所有 UI 显示的人类可读字符串统一走 tr() = QCoreApplication::translate()。
// 如果能从这里拿到 source，菜单（File/Recent/Reload）、QAction 文字
// （Add Key / Copy Keys / Check Map Problems）、对话框 title
// （Object Properties）、面板 section 标题（Visibility/Class）等
// 都会被捕获。之前只做绘制层 Hook，漏掉了「控件创建时就由 tr() 生成文字」的
// 非绘制路径（例如缓存标题、Model/View 的 item text）。
//
// 签名：?translate@QCoreApplication@@SAPEB_WPEB_W1H2@Z   (Qt5, return=QChar const*)
//       参数: (context, key, disambiguation, n)
//       QChar* 实际上是 UTF-16 串（带长度 info 不公开；我们按 null-terminated 读）。
// 注意：QCoreApplication::translate 是 Qt5Core 的导出函数；本 Hook 只收集，
// 不做替换（替换需构造新 QChar* 并处理 ownership，风险高）。抓到的文本会被
// collect_text.py 合并回 translations/*.json，然后 TranslateW 在绘制路径翻译。
// ============================================================================
typedef const unsigned short *(__cdecl *Fn_Translate)(const char *ctx, const char *key,
                                                      const char *disamb, int n);
static Fn_Translate o_qtTranslate = nullptr;

static const unsigned short *__cdecl hk_qtTranslate(const char *ctx, const char *key,
                                                     const char *disamb, int n)
{
    const unsigned short *res = o_qtTranslate(ctx, key, disamb, n);
    if (!t_reentry && res)
    {
        // 找 UTF-16 串长度（Qt 内部不一定 null-term — 加个上限保护）
        int cch = 0;
        const unsigned short *p = res;
        while (cch < 2048 && p[cch]) ++cch;
        if (cch > 0 && cch < 2048)
        {
            ++t_reentry;
            // 用 eto (类别名= Qt 出口) 区分绘制路径的收集
            CollectPush(L"qtr", (const wchar_t *)res, cch);
            --t_reentry;
        }
    }
    return res;
}

// ============================================================================
// Win32 GDI Hook（备用：覆盖非 Qt 的 GDI 绘制）
// ============================================================================
using Fn_ExtTextOutW = BOOL(WINAPI *)(HDC, int, int, UINT, const RECT *, LPCWSTR, UINT, const INT *);
using Fn_TextOutW = BOOL(WINAPI *)(HDC, int, int, LPCWSTR, int);
using Fn_DrawTextW = int(WINAPI *)(HDC, LPCWSTR, int, LPRECT, UINT);
using Fn_OutputDebugStringW = void(WINAPI *)(LPCWSTR);

static Fn_ExtTextOutW o_ExtTextOutW = nullptr;
static Fn_TextOutW o_TextOutW = nullptr;
static Fn_DrawTextW o_DrawTextW = nullptr;
static Fn_OutputDebugStringW o_OutputDebugStringW = nullptr;

static BOOL WINAPI hk_ExtTextOutW(HDC hdc, int x, int y, UINT opts, const RECT *rc,
                                  LPCWSTR str, UINT c, const INT *dx)
{
    if (t_reentry || !str || c == 0)
        return o_ExtTextOutW(hdc, x, y, opts, rc, str, c, dx);
    ++t_reentry;
    void *ra = _ReturnAddress();
    CollectPush(L"eto", str, (int)c);
    std::wstring tmp(str, c);
    const wchar_t *repl = TranslateW(tmp.c_str(), ra);
    BOOL r;
    if (!repl)
        r = o_ExtTextOutW(hdc, x, y, opts, rc, str, c, dx); // 未翻译 -> 保留原文
    else
    {
        UINT nc = (UINT)wcslen(repl);
        const INT *dxp = (nc == c) ? dx : nullptr;
        r = o_ExtTextOutW(hdc, x, y, opts, rc, repl, nc, dxp);
    }
    --t_reentry;
    return r;
}

static BOOL WINAPI hk_TextOutW(HDC hdc, int x, int y, LPCWSTR str, int c)
{
    if (t_reentry || !str || c <= 0)
        return o_TextOutW(hdc, x, y, str, c);
    ++t_reentry;
    void *ra = _ReturnAddress();
    CollectPush(L"to", str, c);
    std::wstring tmp(str, c);
    const wchar_t *repl = TranslateW(tmp.c_str(), ra);
    BOOL r = (!repl)
                 ? o_TextOutW(hdc, x, y, str, c) // 未翻译 -> 保留原文
                 : o_TextOutW(hdc, x, y, repl, (int)wcslen(repl));
    --t_reentry;
    return r;
}

static int WINAPI hk_DrawTextW(HDC hdc, LPCWSTR str, int c, LPRECT rc, UINT fmt)
{
    if (t_reentry || !str)
        return o_DrawTextW(hdc, str, c, rc, fmt);
    ++t_reentry;
    void *ra = _ReturnAddress();
    std::wstring tmp;
    if (c < 0)
        tmp = str ? str : L"";
    else
        tmp.assign(str, c);
    CollectPush(L"dt", tmp.c_str(), (int)tmp.size());
    const wchar_t *repl = TranslateW(tmp.c_str(), ra);
    int r = (!repl)
                ? o_DrawTextW(hdc, str, c, rc, fmt) // 未翻译 -> 保留原文
                : o_DrawTextW(hdc, repl, -1, rc, fmt);
    --t_reentry;
    return r;
}

static void WINAPI hk_OutputDebugStringW(LPCWSTR s)
{
    if (!t_reentry && s && *s)
    {
        ++t_reentry;
        CollectPush(L"ods", s);
        --t_reentry;
    }
    if (o_OutputDebugStringW)
        o_OutputDebugStringW(s);
}

// ============================================================================
// 日志（OutputDebugStringW + 可选文件）
// ============================================================================
static HANDLE g_log = INVALID_HANDLE_VALUE;
static void Log(const wchar_t *fmt, ...)
{
    wchar_t buf[1024];
    va_list ap;
    va_start(ap, fmt);
    _vsnwprintf_s(buf, _countof(buf), _TRUNCATE, fmt, ap);
    va_end(ap);
    OutputDebugStringW(buf);
    if (g_log != INVALID_HANDLE_VALUE)
    {
        DWORD w = 0;
        std::wstring line = std::wstring(buf) + L"\r\n";
        WriteFile(g_log, line.data(), (DWORD)(line.size() * sizeof(wchar_t)), &w, nullptr);
    }
}

static DWORD g_pid = 0;
static bool WaitForQtLoaded(DWORD timeout_ms = 10000)
{
    // 等待 Qt5Core / Qt5Widgets 中的任一加载完成（说明 cs2 tools UI 已出现）
    auto start = GetTickCount64();
    while (GetTickCount64() - start < timeout_ms)
    {
        HMODULE mods[256];
        DWORD cbNeeded = 0;
        if (EnumProcessModules(GetCurrentProcess(), mods, sizeof(mods), &cbNeeded))
        {
            wchar_t name[MAX_PATH];
            for (DWORD i = 0; i < cbNeeded / sizeof(HMODULE); ++i)
            {
                if (!GetModuleBaseNameW(GetCurrentProcess(), mods[i], name, _countof(name)))
                    continue;
                std::wstring n = name;
                for (auto &c : n)
                    c = (wchar_t)towlower(c);
                if (n.find(L"qt5core") != std::wstring::npos ||
                    n.find(L"qt5widgets") != std::wstring::npos)
                    return true;
            }
        }
        Sleep(200);
    }
    return true; // 继续尝试，就算没有 Qt 也能 Hook Win32 层
}

static bool InstallHooks()
{
    if (MH_Initialize() != MH_OK)
    {
        Log(L"[cs2cnloc] MH_Initialize failed");
        return false;
    }

    HMODULE hGdi32 = GetModuleHandleW(L"gdi32.dll");
    HMODULE hUser32 = GetModuleHandleW(L"user32.dll");
    if (!hGdi32 || !hUser32)
    {
        Log(L"[cs2cnloc] missing gdi32 / user32");
        return false;
    }

    auto hook = [&](const wchar_t *mod, const char *name, void *detour, void **orig) -> bool
    {
        HMODULE h = GetModuleHandleW(mod);
        if (!h)
            return false;
        void *tgt = GetProcAddress(h, name);
        if (!tgt)
            return false;
        if (MH_CreateHook(tgt, detour, orig) != MH_OK)
        {
            Log(L"[cs2cnloc] MH_CreateHook failed for %hs", name);
            return false;
        }
        if (MH_QueueEnableHook(tgt) != MH_OK)
            return false;
        Log(L"[cs2cnloc] hooked: %hs", name);
        return true;
    };

    hook(L"gdi32.dll", "ExtTextOutW", &hk_ExtTextOutW, (void **)&o_ExtTextOutW);
    hook(L"gdi32.dll", "TextOutW", &hk_TextOutW, (void **)&o_TextOutW);
    hook(L"user32.dll", "DrawTextW", &hk_DrawTextW, (void **)&o_DrawTextW);
    hook(L"kernel32.dll", "OutputDebugStringW", &hk_OutputDebugStringW, (void **)&o_OutputDebugStringW);

    // Qt5 QPainter::drawText hooks (8 overloads from Qt5Gui.dll)
    HMODULE hQt5Gui = GetModuleHandleW(L"Qt5Gui.dll");
    if (hQt5Gui)
    {
        auto hookQt = [&](const char *sym, void *detour, void **orig) -> bool
        {
            void *tgt = GetProcAddress(hQt5Gui, sym);
            if (!tgt)
            {
                Log(L"[cs2cnloc] Qt5 symbol not found: %hs", sym);
                return false;
            }
            if (MH_CreateHook(tgt, detour, orig) != MH_OK)
            {
                Log(L"[cs2cnloc] Qt5 MH_CreateHook failed: %hs", sym);
                return false;
            }
            if (MH_QueueEnableHook(tgt) != MH_OK)
                return false;
            Log(L"[cs2cnloc] hooked Qt5: %hs", sym);
            return true;
        };
        hookQt("?drawText@QPainter@@QEAAXAEBVQPoint@@AEBVQString@@@Z", &hk_dt1, (void **)&o_dt1);
        hookQt("?drawText@QPainter@@QEAAXAEBVQPointF@@AEBVQString@@@Z", &hk_dt2, (void **)&o_dt2);
        hookQt("?drawText@QPainter@@QEAAXAEBVQPointF@@AEBVQString@@HH@Z", &hk_dt3, (void **)&o_dt3);
        hookQt("?drawText@QPainter@@QEAAXAEBVQRect@@HAEBVQString@@PEAV2@@Z", &hk_dt4, (void **)&o_dt4);
        hookQt("?drawText@QPainter@@QEAAXAEBVQRectF@@AEBVQString@@AEBVQTextOption@@@Z", &hk_dt5, (void **)&o_dt5);
        hookQt("?drawText@QPainter@@QEAAXAEBVQRectF@@HAEBVQString@@PEAV2@@Z", &hk_dt6, (void **)&o_dt6);
        hookQt("?drawText@QPainter@@QEAAXHHAEBVQString@@@Z", &hk_dt7, (void **)&o_dt7);
        hookQt("?drawText@QPainter@@QEAAXHHHHHAEBVQString@@PEAVQRect@@@Z", &hk_dt8, (void **)&o_dt8);

        // QTextEngine::itemize() — 在文本布局前永久替换 (修复间距问题)
        hookQt("?itemize@QTextEngine@@QEBAXXZ", &hk_itemize, (void **)&o_itemize);

        // QPainter::drawStaticText() — 收集 QStaticText 缓存绘制文本
        // 注意：该 Qt5 版本没有 drawStaticText(QRectF,...) 变体（旧代码用错了符号导致 hook 不生效）。
        // 实际导出 QPoint/QPointF/HH 变体；这里 hook QPointF + QPoint 两版（大列表/属性网格最常用），
        // 函数签名 (self, pos, QStaticText*) 与本 hook 的 3 参一致，只读取 QStaticText 文本。
        hookQt("?drawStaticText@QPainter@@QEAAXAEBVQPointF@@AEBVQStaticText@@@Z",
               &hk_drawStaticText, (void **)&o_drawStaticText);
        // QPoint 版（若 QPointF 版已生效则此项冗余，但不冲突）
        if (!o_drawStaticText)
            hookQt("?drawStaticText@QPainter@@QEAAXAEBVQPoint@@AEBVQStaticText@@@Z",
                   &hk_drawStaticText, (void **)&o_drawStaticText);
    }
    else
    {
        Log(L"[cs2cnloc] Qt5Gui.dll not loaded yet, skipping Qt5 hooks");
    }

    // Qt5Core: QCoreApplication::translate() — 最上游 tr() 出口收集
    HMODULE hQt5Core = GetModuleHandleW(L"Qt5Core.dll");
    if (hQt5Core)
    {
        void *tgt = GetProcAddress(hQt5Core,
            "?translate@QCoreApplication@@SAPEB_WPEB_W1H2@Z");
        if (tgt && MH_CreateHook(tgt, &hk_qtTranslate, (void **)&o_qtTranslate) == MH_OK &&
            MH_QueueEnableHook(tgt) == MH_OK)
        {
            Log(L"[cs2cnloc] hooked Qt5: QCoreApplication::translate (tr() collector)");
        }
    }

    bool atLeastOne = o_ExtTextOutW || o_TextOutW || o_DrawTextW ||
                      o_dt1 || o_dt2 || o_dt3 || o_dt4 || o_dt5 ||
                      o_dt6 || o_dt7 || o_dt8 || o_itemize || o_drawStaticText ||
                      o_qtTranslate;
    if (!atLeastOne)
    {
        Log(L"[cs2cnloc] no hooks installed");
        return false;
    }

    if (MH_ApplyQueued() != MH_OK)
    {
        Log(L"[cs2cnloc] MH_ApplyQueued failed");
        return false;
    }
    Log(L"[cs2cnloc] hooks applied (pid=%lu, collect=%d)", g_pid, g_collect ? 1 : 0);
    return true;
}

static DWORD WINAPI InitThread(LPVOID)
{
    // 1) 解析 DLL 自身路径，在同目录找 translation.json
    wchar_t mod_path[MAX_PATH];
    GetModuleFileNameW((HMODULE)&__ImageBase, mod_path, _countof(mod_path));
    std::wstring dir = mod_path;
    auto slash = dir.find_last_of(L"\\/");
    if (slash != std::wstring::npos)
        dir.resize(slash + 1);
    std::wstring tdir = dir + L"translations\\";
    std::wstring logpath = dir + L"cs2cnloc.log";

    g_log = CreateFileW(logpath.c_str(), FILE_APPEND_DATA, FILE_SHARE_READ | FILE_SHARE_WRITE,
                        nullptr, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    Log(L"[cs2cnloc] attach (mod=%s)", mod_path);

    // 1.5) 初始化收集器（在 hook 之前）。
    //     默认规则：若 DLL 同目录存在 .collect 文件，或 translations/*.json 中没有任何非空译文 → 进入收集模式
    InitCollect(dir);

    // 2) 载入所有翻译表（per-DLL + common + legacy translation.json）
    size_t total = LoadAllTranslations(dir);
    if (total == 0)
    {
        Log(L"[cs2cnloc] WARNING: no translations loaded (empty translations dir). "
            L"Hooked draws keep original text.");
    }
    else
    {
        std::shared_lock<std::shared_mutex> lk(g_dict_mu);
        size_t mod_sum = 0;
        for (auto &kv : g_mods)
            mod_sum += kv.second.w.size();
        Log(L"[cs2cnloc] loaded %zu total entries (modules=%zu files=%zu, legacy=%zu, common=%zu). "
            L"Missing entries keep their original text.",
            total, g_mods.size(), mod_sum, g_legacy.w.size(), g_common.w.size());
    }
    if (g_collect)
        Log(L"[cs2cnloc] COLLECT MODE ON (saving to collected_texts.jsonl)");

    // 3) 等 Qt / UI 环境到位
    WaitForQtLoaded(15000);

    // 4) 安装 Hook
    if (InstallHooks())
    {
        Log(L"[cs2cnloc] Ready.");
    }
    return 0;
}

BOOL APIENTRY DllMain(HMODULE mod, DWORD reason, LPVOID)
{
    if (reason == DLL_PROCESS_ATTACH)
    {
        DisableThreadLibraryCalls(mod);
        g_pid = GetCurrentProcessId();
        HANDLE t = CreateThread(nullptr, 0, InitThread, mod, 0, nullptr);
        if (t)
            CloseHandle(t);
    }
    return TRUE;
}
