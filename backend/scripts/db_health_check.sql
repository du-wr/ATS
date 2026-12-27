-- ============================================================
--  数据库巡检 SQL（E5）
--
--  由 db_health_check.ps1 调用，也可手工执行：
--    mysql --login-path=f2app --table --default-character-set=utf8mb4 -e "source db_health_check.sql"
--
--  六段：实例概况 / 慢查询 / 索引使用 / 表体积 / 连接与锁 / 结论提示
-- ============================================================

SELECT '1) 实例概况' AS section;

SELECT
    @@version                                                              AS mysql_version,
    (SELECT COUNT(*) FROM information_schema.processlist)                  AS threads_connected,
    @@max_connections                                                      AS max_connections,
    ROUND((SELECT COUNT(*) FROM information_schema.processlist)
          / @@max_connections * 100, 1)                                    AS conn_usage_pct;

-- QPS 与运行时长：Questions / Uptime
SELECT
    (SELECT VARIABLE_VALUE FROM performance_schema.global_status
      WHERE VARIABLE_NAME = 'Uptime')                                      AS uptime_sec,
    (SELECT VARIABLE_VALUE FROM performance_schema.global_status
      WHERE VARIABLE_NAME = 'Questions')                                   AS total_questions,
    ROUND(
        (SELECT VARIABLE_VALUE FROM performance_schema.global_status WHERE VARIABLE_NAME = 'Questions')
        / (SELECT VARIABLE_VALUE FROM performance_schema.global_status WHERE VARIABLE_NAME = 'Uptime'),
        2)                                                                 AS avg_qps;


SELECT '2) 慢查询配置（long_query_time 建议 1s，默认 10s 对 Web 应用太宽松）' AS section;

SHOW VARIABLES WHERE Variable_name IN (
    'slow_query_log', 'slow_query_log_file', 'long_query_time',
    'log_output', 'log_queries_not_using_indexes'
);


SELECT '2.1) 平均耗时最长的语句 TOP10（来自 performance_schema，与慢日志开关无关）' AS section;

SELECT
    ROUND(AVG_TIMER_WAIT / 1000000000000, 3)                AS avg_sec,
    COUNT_STAR                                              AS exec_count,
    ROUND(SUM_ROWS_EXAMINED / NULLIF(COUNT_STAR, 0))        AS avg_rows_examined,
    ROUND(SUM_NO_INDEX_USED / NULLIF(COUNT_STAR, 0), 1)     AS avg_no_index_used,
    LEFT(DIGEST_TEXT, 100)                                  AS sql_digest
FROM performance_schema.events_statements_summary_by_digest
WHERE SCHEMA_NAME = 'recruitment'
ORDER BY AVG_TIMER_WAIT DESC
LIMIT 10;


SELECT '3) 未使用索引（实例启动至今 0 次被使用，可考虑删除以降低写放大）' AS section;

SELECT *
FROM sys.schema_unused_indexes
WHERE object_schema = 'recruitment';


SELECT '3.1) 现有索引清单' AS section;

SELECT
    TABLE_NAME                                              AS tbl,
    INDEX_NAME                                              AS idx,
    GROUP_CONCAT(COLUMN_NAME ORDER BY SEQ_IN_INDEX)        AS cols,
    CASE NON_UNIQUE WHEN 0 THEN '唯一' ELSE '普通' END      AS kind
FROM information_schema.STATISTICS
WHERE TABLE_SCHEMA = 'recruitment'
GROUP BY TABLE_NAME, INDEX_NAME, NON_UNIQUE
ORDER BY TABLE_NAME, INDEX_NAME;


SELECT '4) 表体积明细（趋势靠每日快照累积，见 logs/db_health_snapshots.csv）' AS section;

SELECT
    TABLE_NAME                                              AS tbl,
    TABLE_ROWS                                              AS est_rows,
    ROUND(DATA_LENGTH / 1024 / 1024, 2)                     AS data_mb,
    ROUND(INDEX_LENGTH / 1024 / 1024, 2)                    AS index_mb,
    ROUND((DATA_LENGTH + INDEX_LENGTH) / 1024 / 1024, 2)    AS total_mb
FROM information_schema.TABLES
WHERE TABLE_SCHEMA = 'recruitment'
ORDER BY (DATA_LENGTH + INDEX_LENGTH) DESC;


SELECT '5) 连接、锁与异常' AS section;

SELECT
    (SELECT VARIABLE_VALUE FROM performance_schema.global_status
      WHERE VARIABLE_NAME = 'Threads_running')              AS threads_running,
    (SELECT VARIABLE_VALUE FROM performance_schema.global_status
      WHERE VARIABLE_NAME = 'Innodb_row_lock_waits')        AS row_lock_waits,
    (SELECT VARIABLE_VALUE FROM performance_schema.global_status
      WHERE VARIABLE_NAME = 'Innodb_row_lock_time_avg')     AS avg_lock_ms,
    (SELECT VARIABLE_VALUE FROM performance_schema.global_status
      WHERE VARIABLE_NAME = 'Aborted_connects')             AS aborted_connects,
    (SELECT VARIABLE_VALUE FROM performance_schema.global_status
      WHERE VARIABLE_NAME = 'Max_used_connections')         AS max_used_conn;


SELECT '6) 结论提示（满足条件即需处理）' AS section;

SELECT
    CASE WHEN (SELECT COUNT(*) FROM information_schema.processlist)
              / @@max_connections > 0.8
         THEN '连接使用率 > 80%，需扩容或查连接泄漏' ELSE '连接正常' END
    AS conn_advice
UNION ALL
SELECT
    CASE WHEN (SELECT VARIABLE_VALUE FROM performance_schema.global_status
                WHERE VARIABLE_NAME = 'Innodb_row_lock_waits') > 0
         THEN '存在行锁等待，检查长事务与高并发写' ELSE '无行锁等待' END
UNION ALL
SELECT
    CASE WHEN (SELECT VARIABLE_VALUE FROM performance_schema.global_status
                WHERE VARIABLE_NAME = 'Aborted_connects') > 10
         THEN '异常断连偏多，排查网络/凭证错误（含 Docker 宿主转发失败）'
         ELSE '断连正常' END
UNION ALL
SELECT
    CASE WHEN (SELECT COUNT(*) FROM sys.schema_unused_indexes
                WHERE object_schema = 'recruitment') > 0
         THEN '存在未使用索引，评估是否删除以减少写放大' ELSE '索引均有使用' END;