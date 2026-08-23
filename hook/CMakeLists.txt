cmake_minimum_required(VERSION 3.16)
project(cs2cnloc LANGUAGES C CXX)

set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

# -------------- MinHook ----------------------------------------------
# 策略：
#   如果用户自己把 MinHook 源码放到 third_party/minhook（build.bat 会自动做），
#   就从源码编译；否则尝试 find_library 找到已经构建好的 MinHook.x64.lib。
# ---------------------------------------------------------------------
set(MINHOOK_SRC_DIR "${CMAKE_CURRENT_SOURCE_DIR}/third_party/minhook")
if (EXISTS "${MINHOOK_SRC_DIR}/src/hde/hde64.c")
    message(STATUS "Building MinHook from source: ${MINHOOK_SRC_DIR}")
    add_library(MinHook STATIC
        "${MINHOOK_SRC_DIR}/src/buffer.c"
        "${MINHOOK_SRC_DIR}/src/hook.c"
        "${MINHOOK_SRC_DIR}/src/trampoline.c"
        "${MINHOOK_SRC_DIR}/src/hde/hde32.c"
        "${MINHOOK_SRC_DIR}/src/hde/hde64.c"
    )
    target_include_directories(MinHook PUBLIC
        "${MINHOOK_SRC_DIR}/include"
        "${MINHOOK_SRC_DIR}/src"
    )
    target_compile_definitions(MinHook PRIVATE _UNICODE UNICODE)
    set_target_properties(MinHook PROPERTIES
        POSITION_INDEPENDENT_CODE ON
        LINKER_LANGUAGE C
    )
else()
    # fallback: 按库名查找（用户可能自己把 MinHook.x64.lib / include 放到 deps/）
    find_path(MINHOOK_INCLUDE_DIR MinHook.h PATHS "${CMAKE_CURRENT_SOURCE_DIR}/deps/include")
    find_library(MINHOOK_LIBRARY NAMES MinHook.x64 MinHook PATHS "${CMAKE_CURRENT_SOURCE_DIR}/deps/lib")
    if (NOT MINHOOK_INCLUDE_DIR OR NOT MINHOOK_LIBRARY)
        message(FATAL_ERROR
            "MinHook 未找到。请先运行 build.bat（会自动下载源码），"
            "或手动把 include/MinHook.h + MinHook.x64.lib 放到 deps/include 与 deps/lib。")
    endif()
    add_library(MinHook STATIC IMPORTED)
    set_target_properties(MinHook PROPERTIES
        IMPORTED_LOCATION "${MINHOOK_LIBRARY}"
        INTERFACE_INCLUDE_DIRECTORIES "${MINHOOK_INCLUDE_DIR}")
endif()

# -------------- cs2cnloc.dll -----------------------------------------
add_library(cs2cnloc SHARED cs2cnloc.cpp)
target_link_libraries(cs2cnloc PRIVATE MinHook psapi user32 gdi32)
target_compile_definitions(cs2cnloc PRIVATE UNICODE _UNICODE WIN32_LEAN_AND_MEAN)

if (MSVC)
    # /utf-8 强制源文件按 UTF-8 解析（cs2cnloc.cpp 里有中文注释，否则默认 GBK/CP936 会报 C4819
    #        并让词法分析把中文注释里的 byte 当 token，造成“缺少 { / 本地函数定义”等一大串连锁假错误）
    target_compile_options(cs2cnloc PRIVATE /W3 /EHsc /O2 /MT /utf-8 /permissive-)
    target_compile_options(MinHook PRIVATE /utf-8)
    target_link_options(cs2cnloc PRIVATE /OPT:REF /OPT:ICF)
endif()

# 安装规则（可选）：把产物 + translation.json 模板拷到 out/
install(TARGETS cs2cnloc RUNTIME DESTINATION "${CMAKE_CURRENT_SOURCE_DIR}/out")
