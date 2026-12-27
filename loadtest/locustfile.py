"""压测脚本（E3）：列表读接口基线

为什么只压读接口：
- 列表读接口是 HR 日常最高频操作，也是容量规划的主要依据；
- AI 分析接口受外部大模型限流与幂等约束（同一职位+候选人只能分析一次），
  不适合做并发压测，其耗时口径另行实测（见压测报告）。

用法：
    $env:LOADTEST_TOKEN = "<HR 用户的 JWT>"
    .\venv\Scripts\locust.exe -f ..\loadtest\locustfile.py --headless `
        --host http://127.0.0.1:18000 -u 50 -r 10 -t 60s --only-summary

指标解读：
- RPS：每秒成功请求数
- 95%：95 分位响应时间（毫秒）
- Failures：非 2xx 比例，>0 需要看是否为 429/5xx
"""
import os

from locust import HttpUser, between, task

# 令牌由外部注入，避免把测试凭证写进仓库
TOKEN = os.getenv("LOADTEST_TOKEN", "")


class ReadUser(HttpUser):
    """模拟 HR 反复浏览职位、候选人、分析结果"""

    # 真实 HR 点击间隔远大于此；压测下调小以形成稳定压力
    wait_time = between(0.1, 0.5)

    def on_start(self) -> None:
        if TOKEN:
            self.client.headers.update({"Authorization": f"Bearer {TOKEN}"})

    @task(5)
    def list_jobs(self) -> None:
        """职位列表：最热接口"""
        self.client.get("/api/jobs/", name="/api/jobs/")

    @task(3)
    def list_candidates(self) -> None:
        """候选人列表：单次返回全量简历摘要，响应体最大"""
        self.client.get("/api/candidates/", name="/api/candidates/")

    @task(2)
    def list_results(self) -> None:
        """分析结果列表"""
        self.client.get("/api/screening/results", name="/api/screening/results")