# 剩余问题修复副本

以P2验收副本为基线。原项目、原库、既有论文和上轮交付均保持原样。

钱包409和503现在返回稳定code及服务器生成的request_id，服务器wallet_security日志按同一id关联。
日志不记录地址、nonce、签名、cookie、挑战原文或SQL异常文字。历史日志缺失的分支不能倒推恢复。
三个钱包变更接口检查Origin/Referer和浏览器Fetch-Metadata，拒绝外来浏览器来源；
不携带浏览器来源头的已有非浏览器API调用仍可使用。真实浏览器钱包与HTTPS反代需另行联调。

通知异常复现中捕获WinError10048及大量TimeWait，Werkzeug每次请求关闭连接。
新local_server入口使用本机已安装Uvicorn的WSGI适配器保持连接复用，固定127.0.0.1、debug关闭；
必须显式选择本副本instance或.test-output下已存在的合成数据库，不隐式读取环境中的原数据库。
RPC、交易签名、合约地址、真实AI和密码投递均关闭，不加载祖先.env；不安装或常驻新服务。

单次人工启动形式为 python app.py --database .test-output/已存在的合成库.sqlite。
完整验收用上级run_http_validation.py自动生成合成库、分配回环端口并在结束时关闭服务，
不需要人工启动额外服务。正式矩阵用run_formal_http_matrix.py串行执行，勿重复启动同一任务。
本入口服务本地验证，不等同于生产部署配置。未修改Windows动态端口范围。

当前还有在途验证；最终验收数字以本轮validation原始输出和版本索引为准。
