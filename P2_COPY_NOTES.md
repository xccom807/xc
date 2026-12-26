# 独立修复副本

基线为上一轮 P1 第二批修复副本，禁止直接用本副本连接原数据库或填入真实私钥。
本轮只允许合成 SQLite、Flask 测试客户端、模拟 RPC、Node VM 和离线 geth t8n。
原项目、原数据库和已有 Sepolia 合约均未迁移或替换。

## 数据库入口

应用默认不再调用 create_all。schema_manager.py 是独立的 v3 安装与升级入口，
仅接受本副本 instance 或 .test-output 内的文件。验收使用 .test-output 下合成库。
空库安装执行 schema_v3/0001.sql；升级仅接受 schema_v3/previous.sql 的完整结构，
核对列类型、非空、主键、外键及唯一约束；未知/残缺/含额外表结构拒绝并回滚。
旧 Alembic 历史未改写，不能声称 flask db upgrade 已修复。
历史 blocks 加 hash_version=1，保留原摘要；新块使用版本2。
历史未验证钱包声明保存到 wallet_claim_quarantine 后释放占用；
有冻结绑定关联或外键不一致时拒绝自动处理。已验证钱包不改变。
遗留 evidence.file_path 不读取或自动搬运，需要另行授权的附件迁移。

## 链与钱包

只识别 SBT_V2_CONTRACT_ADDRESS、ESCROW_V2_CONTRACT_ADDRESS，默认空。
ReputationSBT、TaskEscrow 的 protocolVersion 为2。ABI 由本轮离线编译生成。
前端钱包调用仍需真实部署与联调才能验收，本轮只使用钱包替身。
后端签名和广播保持关闭；管理员只准备快照及核验外部已有交易回执。
候选/待确认/回滚/未知/被替换/已确认分别记录，不将交易哈希当作发布成功。
仅为当前链上根匹配的已确认成员快照出具证明，信誉分或地址变化须重新发布。

## 附件

新附件在 instance/private-evidence 或明确配置的 EVIDENCE_STORAGE_DIR 下保存，
名称为随机不透明键，下载经登录、当事方/管理员或争议仲裁访问条件检查。
旧 static/uploads 目录的所有大小写形式停止公开服务；不自动搬迁原附件。

## 复核

在上级目录执行 python -B run_isolated_tests.py；guard 在导入应用前禁用网络、
原项目访问和副本外数据库。依赖复用既有只读安装，未安装新服务或依赖。
compile_contracts.cjs 离线编译；run_contract_verification.py 和 run_sbt_verification.py
仅对预分配运行时代码执行本地状态转换，不执行构造器、CREATE 或广播。
这些工具输出目录要求不存在，不应覆盖已有验收目录；重复执行使用新的任务输出。
