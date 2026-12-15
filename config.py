# 全局配置：集中管理模板识别、屏幕捕获和输入操作参数。
import os

from paths import ICON_DIR   # 路径只在 paths.py 里算（见那里的说明）


# ==================== 全局配置 ====================
THRESHOLD = 0.8                    # 模板匹配阈值
USE_MULTI_SCALE = True              # 是否启用多尺度匹配
SCALE_RANGE = (0.8, 1.2)            # 缩放范围
SCALE_STEP = 0.05                   # 缩放步长
MONITOR_INDEX = 1                   # 截屏监视器编号（0=全部，1=主屏）
SHOW_PREVIEW = False                # 是否显示 OpenCV 预览窗口
CLICK_DELAY = 0.05                  # 点击前后的移动延迟，尽量更快
DEFAULT_TIMEOUT = 50.0               # 默认等待超时时间
DEFAULT_POLL_INTERVAL = 0.1        # 扫描间隔，减少反应延迟
DEFAULT_RETRY_INTERVAL = 1.0       # 步骤级重试的默认间隔（秒）；重试次数默认 0 表示不启用
OCR_MIN_CONFIDENCE = 0.5           # OCR 结果的最低置信度（低于它的文字不算命中）

# ==================== 识别算法增强（2026-10-28） ====================
# 1) 上次命中位置优先搜索：先在上次位置附近找（半径 300 + 模板半宽），未命中再退回框选/全屏
PREFERRED_SEARCH_RADIUS = 300

# P0：分辨率归一化 / 粗到细（自动，无新增步骤字段）
# 0 = 自动（用模板首次命中时的屏幕高度做参考）；也可固定为 720/1080
MATCH_REFERENCE_HEIGHT = 0
# 粗到细：大屏幕先降采样粗搜，再在原分辨率精修
COARSE_TO_FINE = True
COARSE_MIN_AREA = 900000          # 归一化后画面面积超过该值才启用粗搜
COARSE_FACTOR = 0.5
COARSE_MISS_MARGIN = 0.12        # 粗搜最高分低于「阈值-该值」时，认为目标不在，跳过全分辨率扫描
# 2) 透明 PNG 模板使用 alpha 掩膜匹配；命中后做颜色二次校验
USE_TEMPLATE_MASK = True
COLOR_CHECK_ENABLED = True
COLOR_CHECK_TOLERANCE = 48.0
COLOR_GRID_ENABLED = True
STATIC_MISS_CACHE = True
LOCAL_CHANGE_SEARCH = True
FINE_SCALE_SEARCH = True
STRUCTURE_RERANK = False
ADAPTIVE_PYRAMID = True
EDGE_RERANK = False
OCR_RETRY_LINE = True
# 3) 多帧确认：大于 1 时连续命中同样位置 N 帧才点击（1=旧行为）
RECOGNITION_CONFIRM_FRAMES = 1
# 4) OCR：区域裁剪预处理 + 编辑距离模糊匹配
OCR_PREPROCESS = True

# OCR 速度优化（2026-10-28）
OCR_MAX_WIDTH = 1280              # 大图先缩到该宽度再识别（1920px 全屏约 4.6s→1.7s）
OCR_FAST_LINE = True              # 单行小 ROI（高度≤80、宽高比≥2.2）直接走 rec，跳过检测
OCR_FAST_LINE_MAX_HEIGHT = 80
OCR_FAST_LINE_MIN_ASPECT = 2.2
OCR_CACHE = True                  # 同一画面相同 ROI 的 OCR 结果复用（等待静态画面时不重复识别）
OCR_FUZZY = True
OCR_FUZZY_RATIO = 0.86
# 5) 模板匹配失败后 ORB 特征匹配兜底（只在 execute_task 识别流程启用）
FEATURE_FALLBACK = False          # 默认关闭；开启后模板未命中会用 ORB 兜底（慢，按需）
FEATURE_MIN_MATCHES = 10
# ============================================================

# ==================== 版本与自动更新（F11） ====================
# 程序版本号：打包版与源码版同源。发版时改这里 + 打同号 tag。
APP_VERSION = "0.6.0"
UPDATE_REPO = "Gewehr-41/VisionFlow_Automator"   # GitHub 仓库（查 Releases）
CHECK_UPDATE_ON_START = True       # 启动后在后台检查一次更新（只提示，不自动下载）
UPDATE_CHECK_TIMEOUT = 4.0         # 单次请求超时（秒）；超时/断网时静默跳过
UPDATE_PROXY = ""                  # 留空 = 自动探测（环境变量 → Windows 系统代理 → 直连）
# ============================================================

# 后台窗口模式
USE_WINDOW_MODE = True              # 是否优先按指定窗口区域识别
TARGET_WINDOW_TITLE = None          # 例如: "Your Game"，None 表示使用前台窗口或屏幕
STOP_HOTKEY = "ctrl+c"              # 全局停止快捷键。注意：RegisterHotKey 是系统级拦截，
                                    # 脚本运行期间按 ctrl+c 会直接停止脚本（不会触发复制）；
                                    # 脚本停止后热键自动注销，ctrl+c 恢复正常。若不需要 ctrl+c
                                    # 可改为 ctrl+alt+f9 等不易冲突的组合。
# =================================================
