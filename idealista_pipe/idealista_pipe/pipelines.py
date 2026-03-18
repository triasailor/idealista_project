# Define your item pipelines here
#
# Don't forget to add your pipeline to the ITEM_PIPELINES setting
# See: https://docs.scrapy.org/en/latest/topics/item-pipeline.html


# useful for handling different item types with a single interface

import psycopg2
from psycopg2.extras import execute_values

class PostgresPipeline:
    def __init__(self, dsn, batch_size=50, table_name="idealista_listings_v2"):
        self.dsn = dsn
        self.batch_size = batch_size
        self.table_name = table_name
        self.conn = None
        self.cur = None

        # store latest row by id (dedupe within batch)
        self.buffer_by_id = {}

    @classmethod
    def from_crawler(cls, crawler):
        return cls(
            dsn=crawler.settings.get("PG_DSN"),
            batch_size=crawler.settings.getint("PG_BATCH_SIZE", 50),
            table_name=crawler.settings.get("PG_TABLE", "idealista_listings_v2"),
        )

    def open_spider(self, spider):
        self.conn = psycopg2.connect(self.dsn)
        self.cur = self.conn.cursor()

    def close_spider(self, spider):
        self.flush()
        try:
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise
        finally:
            self.cur.close()
            self.conn.close()

    def process_item(self, item, spider):

        if not item.get("id"):
            return item

        try:
            item_id = int(item["id"])
        except Exception:
            return item

        row = (
            item_id,
            item.get("province", ""),
            item.get("municipality", ""),
            item.get("price", ""),
            item.get("surface", ""),
            item.get("title", ""),
            item.get("type", ""),
            item.get("year", ""),
            item.get("consumption", ""),
            item.get("emissions", ""),
            item.get("url", ""),
        )

        # keep latest row per id within batch
        self.buffer_by_id[item_id] = row

        if len(self.buffer_by_id) >= self.batch_size:
            self.flush()

        return item

    def flush(self):

        if not self.buffer_by_id:
            return

        rows = list(self.buffer_by_id.values())

        sql = f"""
        INSERT INTO {self.table_name}
        (id, province, municipality, price, surface, title, type, year, consumption, emissions, url)
        VALUES %s
        ON CONFLICT (id) DO UPDATE SET
            province = EXCLUDED.province,
            municipality = EXCLUDED.municipality,
            price = EXCLUDED.price,
            surface = EXCLUDED.surface,
            title = EXCLUDED.title,
            type = EXCLUDED.type,
            year = EXCLUDED.year,
            consumption = EXCLUDED.consumption,
            emissions = EXCLUDED.emissions,
            url = EXCLUDED.url;
        """

        try:
            execute_values(self.cur, sql, rows)
            self.conn.commit()
            self.buffer_by_id.clear()

        except Exception as e:
            # critical recovery from aborted transaction
            print("⚠️ DB batch failed:", e)
            self.conn.rollback()
            self.buffer_by_id.clear()
            raise

