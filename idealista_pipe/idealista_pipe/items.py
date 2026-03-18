# Define here the models for your scraped items
#
# See documentation in:
# https://docs.scrapy.org/en/latest/topics/items.html

import scrapy

class IdealistaItem(scrapy.Item):
    id = scrapy.Field()
    province = scrapy.Field()
    municipality = scrapy.Field()
    price = scrapy.Field()
    surface = scrapy.Field()
    title = scrapy.Field()
    type = scrapy.Field()
    year = scrapy.Field()
    consumption = scrapy.Field()
    emissions = scrapy.Field()
    url = scrapy.Field()

