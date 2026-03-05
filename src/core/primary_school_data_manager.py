"""
香港小学概览数据管理模块
用于从 DATA.GOV.HK 自动获取最新的《小学概览》CSV 数据并存储到 SQLite 数据库。
作者：AI Assistant
日期：2026-01-29
"""

import requests
import csv
import sqlite3
import logging
import sys
import re
from playwright.sync_api import sync_playwright
from bs4 import BeautifulSoup
from datetime import datetime
from typing import Optional, List, Dict, Any

# 配置日志
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    stream=sys.stdout
)
logger = logging.getLogger(__name__)


class PrimarySchoolDataManager:
    """小学概览数据管理器"""

    # DATA.GOV.HK 简体中文 API 端点
    API_BASE = "https://data.gov.hk/sc-data/api/3/action"
    RESOURCE_ID = "965d2cec-f3f0-4635-b633-d65ffaa01d19"  # 小学概览2025资源ID

    def __init__(self, db_path: str = "primary_schools.db"):
        """
        初始化管理器
        :param db_path: SQLite 数据库文件路径
        """
        self.db_path = db_path
        self.csv_url: Optional[str] = None
        self.column_names: List[str] = []

    def get_resource_id_for_year(target_year="2025"):
        """
        从香港数据政府网站获取指定年份小学概览的资源ID和下载链接
        :param target_year: 目标年份，例如 "2025"
        :return: 包含资源ID和下载URL的字典，如果未找到则返回None
        """
        url = "https://data.gov.hk/sc-data/api/3/action"

        with sync_playwright() as p:
            # 启动浏览器（这里使用无头模式，即不显示界面）
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()

            # 设置较长的超时时间，等待页面加载
            page.goto(url, timeout=60000)

            # 等待关键元素出现，确保数据已经渲染
            # 根据观察，可以等待一个包含“资源”字样的元素，或等待特定的li标签出现
            page.wait_for_selector('li[data-name-sc]', timeout=10000)

            # 获取完整的页面HTML
            html = page.content()
            browser.close()

        # 使用BeautifulSoup解析HTML
        soup = BeautifulSoup(html, 'html.parser')

        # 1. 查找所有带有 data-name-sc 属性的 li 标签
        target_li = None
        for li in soup.find_all('li', attrs={'data-name-sc': True}):
            data_name_sc = li.get('data-name-sc', '')
            # 匹配目标年份，例如 "小学概览2025(简体中文)"
            if target_year in data_name_sc and '小学概览' in data_name_sc:
                target_li = li
                break

        if not target_li:
            print(f"未找到年份为 {target_year} 的资源项")
            return None

        # 2. 在该 li 标签内查找 href 中包含 '/resource/' 的 a 标签
        a_tag = target_li.find('a', href=re.compile(r'/resource/'))
        if not a_tag:
            print("找到li标签，但未找到包含resource的链接")
            return None

        href = a_tag.get('href', '')
        # 提取资源ID：/resource/17db0005-2bf1-42b7-9bc1-6b8773f39516
        match = re.search(r'/resource/([a-f0-9\-]+)', href)
        if not match:
            print("无法从href中提取资源ID")
            return None

        return match.group(1)

    def _get_csv_url_from_api(self) -> str:
        """
        通过 CKAN API 获取最新的 CSV 文件下载地址
        :return: CSV 文件的直接下载 URL
        :raises: 当 API 请求失败或返回错误时抛出异常
        """
        api_url = f"{self.API_BASE}/resource_show?id={self.RESOURCE_ID}"
        logger.info(f"正在请求API: {api_url}")

        try:
            response = requests.get(api_url, timeout=30)
            response.raise_for_status()
            data = response.json()

            if not data.get("success"):
                error_msg = data.get("error", {}).get("message", "未知错误")
                raise RuntimeError(f"API 返回错误: {error_msg}")

            result = data["result"]
            csv_url = result.get("url")

            if not csv_url:
                raise ValueError("API 返回的结果中未找到 CSV 文件地址")

            logger.info(f"成功获取 CSV 地址: {csv_url}")
            logger.info(f"数据集名称: {result.get('name', '未知')}")
            logger.info(f"最后更新: {result.get('metadata_modified', '未知')}")

            return csv_url

        except requests.exceptions.RequestException as e:
            logger.error(f"网络请求失败: {e}")
            raise
        except (KeyError, ValueError) as e:
            logger.error(f"解析API响应失败: {e}")
            raise

    def download_csv(self) -> List[Dict[str, Any]]:
        """
        下载并解析 CSV 文件
        :return: 包含所有行数据的字典列表
        """
        # 1. 获取最新的 CSV 地址
        if not self.csv_url:
            self.csv_url = self._get_csv_url_from_api()

        logger.info(f"开始下载 CSV 文件: {self.csv_url}")

        try:
            response = requests.get(self.csv_url, timeout=60)
            response.raise_for_status()

            # 检测文件编码（通常为 UTF-8，但做一下检测更安全）
            content = response.content
            decoded_content = content.decode('utf-8-sig')

            # 解析 CSV
            lines = decoded_content.splitlines()
            reader = csv.DictReader(lines)

            self.column_names = reader.fieldnames or []
            rows = list(reader)

            logger.info(f"CSV 下载解析完成，共 {len(rows)} 行，{len(self.column_names)} 列")
            logger.info(f"列名: {self.column_names[:5]}...")  # 只显示前5个列名

            return rows

        except requests.exceptions.RequestException as e:
            logger.error(f"下载 CSV 文件失败: {e}")
            raise
        except UnicodeDecodeError as e:
            logger.error(f"CSV 文件编码解析失败: {e}")
            raise
        except csv.Error as e:
            logger.error(f"CSV 格式错误: {e}")
            raise

    def _create_table(self, cursor: sqlite3.Cursor) -> None:
        """
        根据 CSV 列名创建数据库表（如果不存在）
        注意：SQLite 支持中文列名，但为了查询方便，这里将列名转换为英文别名（col_0, col_1...）
             同时保留原始列名作为注释。
        :param cursor: 数据库游标
        """
        # 生成列定义（使用英文别名，但存储原始列名）
        columns = []
        for i, col_name in enumerate(self.column_names):
            # 清理列名（移除空格和特殊字符，用于创建安全的字段名）
            safe_name = f"col_{i}"
            columns.append(f"{safe_name} TEXT")  # 全部使用 TEXT 类型

        # 创建主表
        create_sql = f"""
        CREATE TABLE IF NOT EXISTS primary_schools (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            {', '.join(columns)},
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            batch_id TEXT
        )
        """
        cursor.execute(create_sql)

        # 创建元数据表，用于存储列名映射和更新记录
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS meta_info (
            key TEXT PRIMARY KEY,
            value TEXT
        )
        """)

        # 保存列名映射
        for i, col_name in enumerate(self.column_names):
            cursor.execute(
                "INSERT OR REPLACE INTO meta_info (key, value) VALUES (?, ?)",
                (f"column_{i}_original", col_name)
            )

        logger.info(f"数据库表结构已就绪，共 {len(self.column_names)} 列")

    def save_to_db(self, rows: List[Dict[str, Any]], batch_id: Optional[str] = None) -> int:
        """
        将数据保存到数据库（先清空旧数据，再插入新数据）
        :param rows: 要保存的数据行
        :param batch_id: 批次ID，用于标识同一批更新（默认为当前时间戳）
        :return: 插入的行数
        """
        if not rows:
            logger.warning("没有数据需要保存")
            return 0

        if not batch_id:
            batch_id = datetime.now().strftime("%Y%m%d_%H%M%S")

        conn = None
        try:
            conn = sqlite3.connect(self.db_path)
            cursor = conn.cursor()

            # 1. 创建表（如果不存在）
            self._create_table(cursor)

            # 2. 清空现有数据（实现覆盖更新）
            cursor.execute("DELETE FROM primary_schools")
            logger.info("已清空现有数据")

            # 3. 准备插入语句
            placeholders = ", ".join(["?"] * (len(self.column_names) + 1))  # +1 用于 batch_id
            columns = [f"col_{i}" for i in range(len(self.column_names))]
            insert_sql = f"""
            INSERT INTO primary_schools ({', '.join(columns)}, batch_id)
            VALUES ({placeholders})
            """

            # 4. 插入数据
            inserted_count = 0
            for row in rows:
                # 确保每一行都有所有列的值（缺失的列用空字符串填充）
                values = [row.get(col, "") for col in self.column_names]
                values.append(batch_id)
                cursor.execute(insert_sql, values)
                inserted_count += 1

            # 5. 保存更新元数据
            cursor.execute(
                "INSERT OR REPLACE INTO meta_info (key, value) VALUES (?, ?)",
                ("last_update_time", datetime.now().isoformat())
            )
            cursor.execute(
                "INSERT OR REPLACE INTO meta_info (key, value) VALUES (?, ?)",
                ("last_batch_id", batch_id)
            )
            cursor.execute(
                "INSERT OR REPLACE INTO meta_info (key, value) VALUES (?, ?)",
                ("source_csv_url", self.csv_url or "")
            )

            conn.commit()
            logger.info(f"成功插入 {inserted_count} 行数据，批次ID: {batch_id}")

            return inserted_count

        except sqlite3.Error as e:
            logger.error(f"数据库操作失败: {e}")
            if conn:
                conn.rollback()
            raise
        finally:
            if conn:
                conn.close()

    def update(self) -> int:
        """
        执行完整更新流程：下载最新 CSV 并覆盖数据库
        :return: 插入的行数
        """
        logger.info("开始执行数据更新流程")
        start_time = datetime.now()

        try:
            # 1. 下载并解析 CSV
            rows = self.download_csv()

            # 2. 保存到数据库（覆盖旧数据）
            batch_id = start_time.strftime("%Y%m%d_%H%M%S")
            count = self.save_to_db(rows, batch_id)

            elapsed = (datetime.now() - start_time).total_seconds()
            logger.info(f"数据更新完成，共处理 {count} 行，耗时 {elapsed:.2f} 秒")

            return count

        except Exception as e:
            logger.error(f"更新流程失败: {e}")
            raise

    def get_db_info(self) -> Dict[str, Any]:
        """
        获取数据库基本信息
        :return: 包含数据库信息的字典
        """
        conn = None
        try:
            conn = sqlite3.connect(self.db_path)
            cursor = conn.cursor()

            # 获取数据行数
            cursor.execute("SELECT COUNT(*) FROM primary_schools")
            row_count = cursor.fetchone()[0]

            # 获取最近更新时间
            cursor.execute(
                "SELECT value FROM meta_info WHERE key = 'last_update_time'"
            )
            last_update = cursor.fetchone()
            last_update = last_update[0] if last_update else "未知"

            # 获取列信息
            cursor.execute("PRAGMA table_info(primary_schools)")
            columns = cursor.fetchall()

            return {
                "database_path": self.db_path,
                "table_exists": len(columns) > 0,
                "row_count": row_count,
                "last_update": last_update,
                "column_count": len(columns) - 4,  # 减去 id, created_at, batch_id
                "columns": [col[1] for col in columns if col[1] not in
                           ['id', 'created_at', 'batch_id']]
            }

        except sqlite3.Error as e:
            logger.error(f"获取数据库信息失败: {e}")
            return {}
        finally:
            if conn:
                conn.close()


def main():
    """主函数，用于命令行直接运行"""
    import argparse

    parser = argparse.ArgumentParser(description="香港小学概览数据更新工具")
    parser.add_argument("--db", default="primary_schools.db",
                       help="SQLite 数据库文件路径（默认: primary_schools.db）")
    parser.add_argument("--info", action="store_true",
                       help="显示数据库信息而不更新")
    args = parser.parse_args()

    manager = PrimarySchoolDataManager(db_path=args.db)

    if args.info:
        # 显示数据库信息
        info = manager.get_db_info()
        print("\n=== 数据库信息 ===")
        for key, value in info.items():
            if key == "columns":
                print(f"{key}: {value[:5]}... (共 {len(value)} 列)")
            else:
                print(f"{key}: {value}")
    else:
        # 执行更新
        print(f"开始更新数据，数据库: {args.db}")
        try:
            count = manager.update()
            print(f"更新成功！共插入 {count} 行数据。")
        except Exception as e:
            print(f"更新失败: {e}")
            sys.exit(1)


if __name__ == "__main__":
    main()
