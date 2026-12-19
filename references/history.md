# 备份与恢复

仅受信任的本机操作者按授权执行。使用 `scripts/ledger backup --db "$db"`，
内核把一致性 JSON 写到库旁专用 backups 目录并返回新文件名。禁止覆盖、复制打开的主库、
自动同步或上传。只在已确认来源和隔离目标后运行
`scripts/ledger restore --db "$scratch/new.sqlite" --stdin < "$verified_backup"`。
目标必须尚不存在，校验及装载由内核执行。保留旧库，当前阶段不切换运行实例。

日常撤销见[记账和纠错](record.md)。核对操作编号和依赖后先预览再确认。
