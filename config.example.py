# -*- coding: utf-8 -*-
# 修改配置后重启工具。此文件是 Python 代码，只使用可信的本地配置文件。
# 路径可使用 D:/目录，或 r"D:\目录"；相对路径以本文件所在目录为准。
CONFIG = {
    # 微信数据根目录：包含账户文件夹的上一级目录。留空自动查找。
    "database_root": "",
    # 账户文件夹的完整名称，不是昵称；只有一个账户时可留空自动识别。
    "database_account": "",
    # 数据库和密钥缓存目录，请妥善保管。
    "database_cache": "runtime/wechat-cache",
    # 当前微信版本已验证的 UIA 配置路径，用于桌面发送；升级微信后需重新验证。
    "uia_profile": "uia-profile.local.json",
    # 业务进度数据库，不要随意删除，避免重复发送或丢失采集进度。
    "state_db": "runtime/collector.sqlite3",
    # 首次读取每个数据库分片的历史条数。大群可适当增加；之后增量采集。
    "initial_history": 10000,
    # 时间检查与摘要重试间隔（5～30秒）；仅每天 08:00 启动一次，错过不补跑。
    # 日报范围固定为昨天 08:00（含）至今天 08:00（不含）。
    "poll_seconds": 30,
    # 来源群和总目标群统一在此配置；用环境配置菜单第 3 项查询群 ID。
    # 来源群只需填写项目名；同名项目的多个群在总报中相邻排列。省略项目名时使用群名。
    # 总目标群只能有一个，仅接收额外汇总，不影响来源群各自的日报。
    "groups": [
        # {
        #     "name": "项目工作群",              # 准确群名，用于发送和 NAS 文件夹命名。
        #     "username": "实际群ID@chatroom",    # 稳定的群 ID，不能用昵称代替。
        #     "is_summary_target": False,         # 普通来源群；省略时默认 False。
        #     "project_name": "项目A",            # 项目展示名称，同一项目请使用相同名称。
        #     "summary_enabled": True,            # 自身总结：是否发送该群日报，默认 True。
        #     "aggregate_enabled": True,          # 全部总结：是否纳入总目标群，默认 True。
        #     "collect_files": True,              # 是否收集该群附件。
        #     "exclude_senders": [{"username": "wxid_成员", "name": "姓名或备注"}],
        #     # 仅 username 参与过滤，name 只用于查看；不影响附件收集。
        # },
        # {
        #     "name": "统一日报群",
        #     "username": "实际目标群ID@chatroom",
        #     "is_summary_target": True,          # 总目标群只能有一个；自动开启项目汇总。
        # },
    ],
    # 附件搜索目录留空时自动从当前微信账户识别；下载位置另行修改过时可手动指定。
    # 自动下载本地缺失的附件，与发送共用桌面保护。
    "attachment_download": {
        "enabled": True,
        "batch_size": 2,       # Maximum download attempts per poll.
        "timeout_seconds": 40, # Wait for a matching local file after clicking download.
        "retry_seconds": 60,   # Exponential backoff, up to one hour.
        "history_pages": 10,   # Continue history navigation across polls.
    },
    "attachment_roots": [
        # r"D:\微信文件\账户\msg\file",
    ],
    # 先将附件复制到本地并校验，再上传 NAS；不会删除微信原文件。
    "collection_root": "runtime/collected",
    "nas": {
        # False 时仍本地收集，但不上传。NAS 单文件测试要求开启。
        "enabled": True,
        # 绿联云 SMB 共享路径。根目录自动维护“文件台账.xlsx”。
        # 附件存放于：根目录/群名/消息日期/原文件名。同日重名时追加消息时间后缀。
        # 使用 Windows 已登录共享，或设置 UGREEN_SMB_USERNAME、UGREEN_SMB_PASSWORD。
        "target_root": r"\\192.168.1.10\共享文件夹\微信收集",
    },
    "api": {
        # 兼容 Chat Completions 的根地址，工具自动追加 /chat/completions。
        "base_url": "https://api.openai.com/v1",
        "model": "请填写服务商模型名称",  # 服务商提供的模型 ID。
        "key_env": "WECHAT_SUMMARY_API_KEY",  # 存放 API 密钥的环境变量名称，不是密钥本身。
        "timeout_seconds": 180,  # 单次请求超时秒数。
        "thinking_enabled": True,  # DeepSeek thinking mode.
        "max_tokens": 16384,      # 思考与正文共用的最大令牌数。
    },
    "summary": {
        "max_chars": 800,      # 各群日报及汇总每条消息的字符上限，100～2000。
        "chunk_chars": 12000,  # 长记录分块大小；全部符合条件的文字都会参与总结。
        # 全局排除名单，与各群名单合并；name 只用于查看，不参与过滤。
        # 兼容旧写法 ["wxid_成员"]，也可以混合使用。
        "exclude_senders": [
            # {"username": "wxid_成员", "name": "姓名或备注"},
        ],
        # 摘要使用的简短模板；\n 表示换行，时间范围由工具提供给 API。
        "template": "【24小时群聊摘要 {时间范围}】\n进展：\n①……\n②……\n\n待办：\n①……\n②……\n\n风险：\n①……\n②……",
    },
}
