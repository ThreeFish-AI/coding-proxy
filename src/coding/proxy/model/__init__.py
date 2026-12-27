"""集中化数据模型 — coding-proxy 所有共享类型的单一事实源.

本模块将分散在各处的类型定义（供应商类型、兼容层抽象、认证凭证、
Token 管理、定价模型、共享常量）统一收归于此，遵循正交分解原则
按职责域划分子模块。

从具体子模块导入::

    from coding.proxy.model.vendor import UsageInfo, VendorResponse
    from coding.proxy.model.compat import CanonicalRequest, CompatibilityProfile
"""
