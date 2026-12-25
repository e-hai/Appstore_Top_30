"""Fetch Google Play rankings from the official Play Store web pages.

Google does not expose a public top-charts API. The official collection pages
embed the ranked app list as JSON inside AF_initDataCallback script blocks, so
we parse those blocks and keep the order shown by Google as the official rank.
"""

import html
import http.cookiejar
import json
import logging
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from . import config, db

LOGGER = logging.getLogger(__name__)

PLAY_URL = "https://play.google.com/store/apps"

CALLBACK_RE = re.compile(r">AF_initDataCallback[\s\S]*?</script", re.S)
KEY_RE = re.compile(r"key:\s*'(ds:\d+)'")
VALUE_RE = re.compile(r"data:([\s\S]*?), sideChannel: {}}\);</", re.S)

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0 Safari/537.36"
)

# Google Play's list page no longer embeds chart content in the initial HTML.
# The browser fetches it through the internal batchexecute endpoint; keep the
# request body shape used by google-play-scraper so rankings stay official.
BATCH_BODY_TEMPLATE = (
    "f.req=%5B%5B%5B%22vyAe2%22%2C%22%5B%5Bnull%2C%5B%5B8%2C%5B20%2C${num}%5D%5D%2Ctrue%2Cnull%2C%5B64%2C1%2C195%2C71%2C8%2C72%2C9%2C10%2C11%2C139%2C12%2C16%2C145%2C148%2C150%2C151%2C152%2C27%2C30%2C31%2C96%2C32%2C34%2C163%2C100%2C165%2C104%2C169%2C108%2C110%2C113%2C55%2C56%2C57%2C122%5D%2C%5Bnull%2Cnull%2C%5B%5B%5Btrue%5D%2Cnull%2C%5B%5Bnull%2C%5B%5D%5D%5D%2Cnull%2Cnull%2Cnull%2Cnull%2C%5Bnull%2C2%5D%2Cnull%2Cnull%2Cnull%2Cnull%2Cnull%2Cnull%2C%5B1%5D%2Cnull%2Cnull%2Cnull%2Cnull%2Cnull%2Cnull%2Cnull%2C%5B1%5D%5D%2C%5Bnull%2C%5B%5Bnull%2C%5B%5D%5D%5D%5D%2C%5Bnull%2C%5B%5Bnull%2C%5B%5D%5D%5D%2Cnull%2C%5Btrue%5D%5D%2C%5Bnull%2C%5B%5Bnull%2C%5B%5D%5D%5D%5D%2Cnull%2Cnull%2Cnull%2Cnull%2C%5B%5B%5Bnull%2C%5B%5D%5D%5D%5D%2C%5B%5B%5Bnull%2C%5B%5D%5D%5D%5D%5D%2C%5B%5B%5B%5B7%2C1%5D%2C%5B%5B1%2C73%2C96%2C103%2C97%2C58%2C50%2C92%2C52%2C112%2C69%2C19%2C31%2C101%2C123%2C74%2C49%2C80%2C38%2C20%2C10%2C14%2C79%2C43%2C42%2C139%5D%5D%5D%2C%5B%5B7%2C31%5D%2C%5B%5B1%2C73%2C96%2C103%2C97%2C58%2C50%2C92%2C52%2C112%2C69%2C19%2C31%2C101%2C123%2C74%2C49%2C80%2C38%2C20%2C10%2C14%2C79%2C43%2C42%2C139%5D%5D%5D%2C%5B%5B7%2C104%5D%2C%5B%5B1%2C73%2C96%2C103%2C97%2C58%2C50%2C92%2C52%2C112%2C69%2C19%2C31%2C101%2C123%2C74%2C49%2C80%2C38%2C20%2C10%2C14%2C79%2C43%2C42%2C139%5D%5D%5D%2C%5B%5B7%2C9%5D%2C%5B%5B1%2C73%2C96%2C103%2C97%2C58%2C50%2C92%2C52%2C112%2C69%2C19%2C31%2C101%2C123%2C74%2C49%2C80%2C38%2C20%2C10%2C14%2C79%2C43%2C42%2C139%5D%5D%5D%2C%5B%5B7%2C8%5D%2C%5B%5B1%2C73%2C96%2C103%2C97%2C58%2C50%2C92%2C52%2C112%2C69%2C19%2C31%2C101%2C123%2C74%2C49%2C80%2C38%2C20%2C10%2C14%2C79%2C43%2C42%2C139%5D%5D%5D%2C%5B%5B7%2C27%5D%2C%5B%5B1%2C73%2C96%2C103%2C97%2C58%2C50%2C92%2C52%2C112%2C69%2C19%2C31%2C101%2C123%2C74%2C49%2C80%2C38%2C20%2C10%2C14%2C79%2C43%2C42%2C139%5D%5D%5D%2C%5B%5B7%2C12%5D%2C%5B%5B1%2C73%2C96%2C103%2C97%2C58%2C50%2C92%2C52%2C112%2C69%2C19%2C31%2C101%2C123%2C74%2C49%2C80%2C38%2C20%2C10%2C14%2C79%2C43%2C42%2C139%5D%5D%5D%2C%5B%5B7%2C65%5D%2C%5B%5B1%2C73%2C96%2C103%2C97%2C58%2C50%2C92%2C52%2C112%2C69%2C19%2C31%2C101%2C123%2C74%2C49%2C80%2C38%2C20%2C10%2C14%2C79%2C43%2C42%2C139%5D%5D%5D%2C%5B%5B7%2C110%5D%2C%5B%5B1%2C73%2C96%2C103%2C97%2C58%2C50%2C92%2C52%2C112%2C69%2C19%2C31%2C101%2C123%2C74%2C49%2C80%2C38%2C20%2C10%2C14%2C79%2C43%2C42%2C139%5D%5D%5D%2C%5B%5B7%2C88%5D%2C%5B%5B1%2C73%2C96%2C103%2C97%2C58%2C50%2C92%2C52%2C112%2C69%2C19%2C31%2C101%2C123%2C74%2C49%2C80%2C38%2C20%2C10%2C14%2C79%2C43%2C42%2C139%5D%5D%5D%2C%5B%5B7%2C11%5D%2C%5B%5B1%2C73%2C96%2C103%2C97%2C58%2C50%2C92%2C52%2C112%2C69%2C19%2C31%2C101%2C123%2C74%2C49%2C80%2C38%2C20%2C10%2C14%2C79%2C43%2C42%2C139%5D%5D%5D%2C%5B%5B7%2C56%5D%2C%5B%5B1%2C73%2C96%2C103%2C97%2C58%2C50%2C92%2C52%2C112%2C69%2C19%2C31%2C101%2C123%2C74%2C49%2C80%2C38%2C20%2C10%2C14%2C79%2C43%2C42%2C139%5D%5D%5D%2C%5B%5B7%2C55%5D%2C%5B%5B1%2C73%2C96%2C103%2C97%2C58%2C50%2C92%2C52%2C112%2C69%2C19%2C31%2C101%2C123%2C74%2C49%2C80%2C38%2C20%2C10%2C14%2C79%2C43%2C42%2C139%5D%5D%5D%2C%5B%5B7%2C96%5D%2C%5B%5B1%2C73%2C96%2C103%2C97%2C58%2C50%2C92%2C52%2C112%2C69%2C19%2C31%2C101%2C123%2C74%2C49%2C80%2C38%2C20%2C10%2C14%2C79%2C43%2C42%2C139%5D%5D%5D%2C%5B%5B7%2C10%5D%2C%5B%5B1%2C73%2C96%2C103%2C97%2C58%2C50%2C92%2C52%2C112%2C69%2C19%2C31%2C101%2C123%2C74%2C49%2C80%2C38%2C20%2C10%2C14%2C79%2C43%2C42%2C139%5D%5D%5D%2C%5B%5B7%2C122%5D%2C%5B%5B1%2C73%2C96%2C103%2C97%2C58%2C50%2C92%2C52%2C112%2C69%2C19%2C31%2C101%2C123%2C74%2C49%2C80%2C38%2C20%2C10%2C14%2C79%2C43%2C42%2C139%5D%5D%5D%2C%5B%5B7%2C72%5D%2C%5B%5B1%2C73%2C96%2C103%2C97%2C58%2C50%2C92%2C52%2C112%2C69%2C19%2C31%2C101%2C123%2C74%2C49%2C80%2C38%2C20%2C10%2C14%2C79%2C43%2C42%2C139%5D%5D%5D%2C%5B%5B7%2C71%5D%2C%5B%5B1%2C73%2C96%2C103%2C97%2C58%2C50%2C92%2C52%2C112%2C69%2C19%2C31%2C101%2C123%2C74%2C49%2C80%2C38%2C20%2C10%2C14%2C79%2C43%2C42%2C139%5D%5D%5D%2C%5B%5B7%2C64%5D%2C%5B%5B1%2C73%2C96%2C103%2C97%2C58%2C50%2C92%2C52%2C112%2C69%2C19%2C31%2C101%2C123%2C74%2C49%2C80%2C38%2C20%2C10%2C14%2C79%2C43%2C42%2C139%5D%5D%5D%2C%5B%5B7%2C113%5D%2C%5B%5B1%2C73%2C96%2C103%2C97%2C58%2C50%2C92%2C52%2C112%2C69%2C19%2C31%2C101%2C123%2C74%2C49%2C80%2C38%2C20%2C10%2C14%2C79%2C43%2C42%2C139%5D%5D%5D%2C%5B%5B7%2C139%5D%2C%5B%5B1%2C73%2C96%2C103%2C97%2C58%2C50%2C92%2C52%2C112%2C69%2C19%2C31%2C101%2C123%2C74%2C49%2C80%2C38%2C20%2C10%2C14%2C79%2C43%2C42%2C139%5D%5D%5D%2C%5B%5B7%2C150%5D%2C%5B%5B1%2C73%2C96%2C103%2C97%2C58%2C50%2C92%2C52%2C112%2C69%2C19%2C31%2C101%2C123%2C74%2C49%2C80%2C38%2C20%2C10%2C14%2C79%2C43%2C42%2C139%5D%5D%5D%2C%5B%5B7%2C169%5D%2C%5B%5B1%2C73%2C96%2C103%2C97%2C58%2C50%2C92%2C52%2C112%2C69%2C19%2C31%2C101%2C123%2C74%2C49%2C80%2C38%2C20%2C10%2C14%2C79%2C43%2C42%2C139%5D%5D%5D%2C%5B%5B7%2C165%5D%2C%5B%5B1%2C73%2C96%2C103%2C97%2C58%2C50%2C92%2C52%2C112%2C69%2C19%2C31%2C101%2C123%2C74%2C49%2C80%2C38%2C20%2C10%2C14%2C79%2C43%2C42%2C139%5D%5D%5D%2C%5B%5B7%2C151%5D%2C%5B%5B1%2C73%2C96%2C103%2C97%2C58%2C50%2C92%2C52%2C112%2C69%2C19%2C31%2C101%2C123%2C74%2C49%2C80%2C38%2C20%2C10%2C14%2C79%2C43%2C42%2C139%5D%5D%5D%2C%5B%5B7%2C163%5D%2C%5B%5B1%2C73%2C96%2C103%2C97%2C58%2C50%2C92%2C52%2C112%2C69%2C19%2C31%2C101%2C123%2C74%2C49%2C80%2C38%2C20%2C10%2C14%2C79%2C43%2C42%2C139%5D%5D%5D%2C%5B%5B7%2C32%5D%2C%5B%5B1%2C73%2C96%2C103%2C97%2C58%2C50%2C92%2C52%2C112%2C69%2C19%2C31%2C101%2C123%2C74%2C49%2C80%2C38%2C20%2C10%2C14%2C79%2C43%2C42%2C139%5D%5D%5D%2C%5B%5B7%2C16%5D%2C%5B%5B1%2C73%2C96%2C103%2C97%2C58%2C50%2C92%2C52%2C112%2C69%2C19%2C31%2C101%2C123%2C74%2C49%2C80%2C38%2C20%2C10%2C14%2C79%2C43%2C42%2C139%5D%5D%5D%2C%5B%5B7%2C108%5D%2C%5B%5B1%2C73%2C96%2C103%2C97%2C58%2C50%2C92%2C52%2C112%2C69%2C19%2C31%2C101%2C123%2C74%2C49%2C80%2C38%2C20%2C10%2C14%2C79%2C43%2C42%2C139%5D%5D%5D%2C%5B%5B7%2C100%5D%2C%5B%5B1%2C73%2C96%2C103%2C97%2C58%2C50%2C92%2C52%2C112%2C69%2C19%2C31%2C101%2C123%2C74%2C49%2C80%2C38%2C20%2C10%2C14%2C79%2C43%2C42%2C139%5D%5D%5D%2C%5B%5B9%2C1%5D%2C%5B%5B1%2C7%2C9%2C24%2C12%2C31%2C5%2C15%2C27%2C8%2C13%2C10%5D%5D%5D%2C%5B%5B9%2C31%5D%2C%5B%5B1%2C7%2C9%2C24%2C12%2C31%2C5%2C15%2C27%2C8%2C13%2C10%5D%5D%5D%2C%5B%5B9%2C104%5D%2C%5B%5B1%2C7%2C9%2C24%2C12%2C31%2C5%2C15%2C27%2C8%2C13%2C10%5D%5D%5D%2C%5B%5B9%2C9%5D%2C%5B%5B1%2C7%2C9%2C24%2C12%2C31%2C5%2C15%2C27%2C8%2C13%2C10%5D%5D%5D%2C%5B%5B9%2C8%5D%2C%5B%5B1%2C7%2C9%2C24%2C12%2C31%2C5%2C15%2C27%2C8%2C13%2C10%5D%5D%5D%2C%5B%5B9%2C27%5D%2C%5B%5B1%2C7%2C9%2C24%2C12%2C31%2C5%2C15%2C27%2C8%2C13%2C10%5D%5D%5D%2C%5B%5B9%2C12%5D%2C%5B%5B1%2C7%2C9%2C24%2C12%2C31%2C5%2C15%2C27%2C8%2C13%2C10%5D%5D%5D%2C%5B%5B9%2C65%5D%2C%5B%5B1%2C7%2C9%2C24%2C12%2C31%2C5%2C15%2C27%2C8%2C13%2C10%5D%5D%5D%2C%5B%5B9%2C110%5D%2C%5B%5B1%2C7%2C9%2C24%2C12%2C31%2C5%2C15%2C27%2C8%2C13%2C10%5D%5D%5D%2C%5B%5B9%2C88%5D%2C%5B%5B1%2C7%2C9%2C24%2C12%2C31%2C5%2C15%2C27%2C8%2C13%2C10%5D%5D%5D%2C%5B%5B9%2C11%5D%2C%5B%5B1%2C7%2C9%2C24%2C12%2C31%2C5%2C15%2C27%2C8%2C13%2C10%5D%5D%5D%2C%5B%5B9%2C56%5D%2C%5B%5B1%2C7%2C9%2C24%2C12%2C31%2C5%2C15%2C27%2C8%2C13%2C10%5D%5D%5D%2C%5B%5B9%2C55%5D%2C%5B%5B1%2C7%2C9%2C24%2C12%2C31%2C5%2C15%2C27%2C8%2C13%2C10%5D%5D%5D%2C%5B%5B9%2C96%5D%2C%5B%5B1%2C7%2C9%2C24%2C12%2C31%2C5%2C15%2C27%2C8%2C13%2C10%5D%5D%5D%2C%5B%5B9%2C10%5D%2C%5B%5B1%2C7%2C9%2C24%2C12%2C31%2C5%2C15%2C27%2C8%2C13%2C10%5D%5D%5D%2C%5B%5B9%2C122%5D%2C%5B%5B1%2C7%2C9%2C24%2C12%2C31%2C5%2C15%2C27%2C8%2C13%2C10%5D%5D%5D%2C%5B%5B9%2C72%5D%2C%5B%5B1%2C7%2C9%2C24%2C12%2C31%2C5%2C15%2C27%2C8%2C13%2C10%5D%5D%5D%2C%5B%5B9%2C71%5D%2C%5B%5B1%2C7%2C9%2C24%2C12%2C31%2C5%2C15%2C27%2C8%2C13%2C10%5D%5D%5D%2C%5B%5B9%2C64%5D%2C%5B%5B1%2C7%2C9%2C24%2C12%2C31%2C5%2C15%2C27%2C8%2C13%2C10%5D%5D%5D%2C%5B%5B9%2C113%5D%2C%5B%5B1%2C7%2C9%2C24%2C12%2C31%2C5%2C15%2C27%2C8%2C13%2C10%5D%5D%5D%2C%5B%5B9%2C139%5D%2C%5B%5B1%2C7%2C9%2C24%2C12%2C31%2C5%2C15%2C27%2C8%2C13%2C10%5D%5D%5D%2C%5B%5B9%2C150%5D%2C%5B%5B1%2C7%2C9%2C24%2C12%2C31%2C5%2C15%2C27%2C8%2C13%2C10%5D%5D%5D%2C%5B%5B9%2C169%5D%2C%5B%5B1%2C7%2C9%2C24%2C12%2C31%2C5%2C15%2C27%2C8%2C13%2C10%5D%5D%5D%2C%5B%5B9%2C165%5D%2C%5B%5B1%2C7%2C9%2C24%2C12%2C31%2C5%2C15%2C27%2C8%2C13%2C10%5D%5D%5D%2C%5B%5B9%2C151%5D%2C%5B%5B1%2C7%2C9%2C24%2C12%2C31%2C5%2C15%2C27%2C8%2C13%2C10%5D%5D%5D%2C%5B%5B9%2C163%5D%2C%5B%5B1%2C7%2C9%2C24%2C12%2C31%2C5%2C15%2C27%2C8%2C13%2C10%5D%5D%5D%2C%5B%5B9%2C32%5D%2C%5B%5B1%2C7%2C9%2C24%2C12%2C31%2C5%2C15%2C27%2C8%2C13%2C10%5D%5D%5D%2C%5B%5B9%2C16%5D%2C%5B%5B1%2C7%2C9%2C24%2C12%2C31%2C5%2C15%2C27%2C8%2C13%2C10%5D%5D%5D%2C%5B%5B9%2C108%5D%2C%5B%5B1%2C7%2C9%2C24%2C12%2C31%2C5%2C15%2C27%2C8%2C13%2C10%5D%5D%5D%2C%5B%5B9%2C100%5D%2C%5B%5B1%2C7%2C9%2C24%2C12%2C31%2C5%2C15%2C27%2C8%2C13%2C10%5D%5D%5D%2C%5B%5B17%2C1%5D%2C%5B%5B1%2C7%2C9%2C25%2C13%2C31%2C5%2C41%2C27%2C8%2C14%2C10%5D%5D%5D%2C%5B%5B17%2C31%5D%2C%5B%5B1%2C7%2C9%2C25%2C13%2C31%2C5%2C41%2C27%2C8%2C14%2C10%5D%5D%5D%2C%5B%5B17%2C104%5D%2C%5B%5B1%2C7%2C9%2C25%2C13%2C31%2C5%2C41%2C27%2C8%2C14%2C10%5D%5D%5D%2C%5B%5B17%2C9%5D%2C%5B%5B1%2C7%2C9%2C25%2C13%2C31%2C5%2C41%2C27%2C8%2C14%2C10%5D%5D%5D%2C%5B%5B17%2C8%5D%2C%5B%5B1%2C7%2C9%2C25%2C13%2C31%2C5%2C41%2C27%2C8%2C14%2C10%5D%5D%5D%2C%5B%5B17%2C27%5D%2C%5B%5B1%2C7%2C9%2C25%2C13%2C31%2C5%2C41%2C27%2C8%2C14%2C10%5D%5D%5D%2C%5B%5B17%2C12%5D%2C%5B%5B1%2C7%2C9%2C25%2C13%2C31%2C5%2C41%2C27%2C8%2C14%2C10%5D%5D%5D%2C%5B%5B17%2C65%5D%2C%5B%5B1%2C7%2C9%2C25%2C13%2C31%2C5%2C41%2C27%2C8%2C14%2C10%5D%5D%5D%2C%5B%5B17%2C110%5D%2C%5B%5B1%2C7%2C9%2C25%2C13%2C31%2C5%2C41%2C27%2C8%2C14%2C10%5D%5D%5D%2C%5B%5B17%2C88%5D%2C%5B%5B1%2C7%2C9%2C25%2C13%2C31%2C5%2C41%2C27%2C8%2C14%2C10%5D%5D%5D%2C%5B%5B17%2C11%5D%2C%5B%5B1%2C7%2C9%2C25%2C13%2C31%2C5%2C41%2C27%2C8%2C14%2C10%5D%5D%5D%2C%5B%5B17%2C56%5D%2C%5B%5B1%2C7%2C9%2C25%2C13%2C31%2C5%2C41%2C27%2C8%2C14%2C10%5D%5D%5D%2C%5B%5B17%2C55%5D%2C%5B%5B1%2C7%2C9%2C25%2C13%2C31%2C5%2C41%2C27%2C8%2C14%2C10%5D%5D%5D%2C%5B%5B17%2C96%5D%2C%5B%5B1%2C7%2C9%2C25%2C13%2C31%2C5%2C41%2C27%2C8%2C14%2C10%5D%5D%5D%2C%5B%5B17%2C10%5D%2C%5B%5B1%2C7%2C9%2C25%2C13%2C31%2C5%2C41%2C27%2C8%2C14%2C10%5D%5D%5D%2C%5B%5B17%2C122%5D%2C%5B%5B1%2C7%2C9%2C25%2C13%2C31%2C5%2C41%2C27%2C8%2C14%2C10%5D%5D%5D%2C%5B%5B17%2C72%5D%2C%5B%5B1%2C7%2C9%2C25%2C13%2C31%2C5%2C41%2C27%2C8%2C14%2C10%5D%5D%5D%2C%5B%5B17%2C71%5D%2C%5B%5B1%2C7%2C9%2C25%2C13%2C31%2C5%2C41%2C27%2C8%2C14%2C10%5D%5D%5D%2C%5B%5B17%2C64%5D%2C%5B%5B1%2C7%2C9%2C25%2C13%2C31%2C5%2C41%2C27%2C8%2C14%2C10%5D%5D%5D%2C%5B%5B17%2C113%5D%2C%5B%5B1%2C7%2C9%2C25%2C13%2C31%2C5%2C41%2C27%2C8%2C14%2C10%5D%5D%5D%2C%5B%5B17%2C139%5D%2C%5B%5B1%2C7%2C9%2C25%2C13%2C31%2C5%2C41%2C27%2C8%2C14%2C10%5D%5D%5D%2C%5B%5B17%2C150%5D%2C%5B%5B1%2C7%2C9%2C25%2C13%2C31%2C5%2C41%2C27%2C8%2C14%2C10%5D%5D%5D%2C%5B%5B17%2C169%5D%2C%5B%5B1%2C7%2C9%2C25%2C13%2C31%2C5%2C41%2C27%2C8%2C14%2C10%5D%5D%5D%2C%5B%5B17%2C165%5D%2C%5B%5B1%2C7%2C9%2C25%2C13%2C31%2C5%2C41%2C27%2C8%2C14%2C10%5D%5D%5D%2C%5B%5B17%2C151%5D%2C%5B%5B1%2C7%2C9%2C25%2C13%2C31%2C5%2C41%2C27%2C8%2C14%2C10%5D%5D%5D%2C%5B%5B17%2C163%5D%2C%5B%5B1%2C7%2C9%2C25%2C13%2C31%2C5%2C41%2C27%2C8%2C14%2C10%5D%5D%5D%2C%5B%5B17%2C32%5D%2C%5B%5B1%2C7%2C9%2C25%2C13%2C31%2C5%2C41%2C27%2C8%2C14%2C10%5D%5D%5D%2C%5B%5B17%2C16%5D%2C%5B%5B1%2C7%2C9%2C25%2C13%2C31%2C5%2C41%2C27%2C8%2C14%2C10%5D%5D%5D%2C%5B%5B17%2C108%5D%2C%5B%5B1%2C7%2C9%2C25%2C13%2C31%2C5%2C41%2C27%2C8%2C14%2C10%5D%5D%5D%2C%5B%5B17%2C100%5D%2C%5B%5B1%2C7%2C9%2C25%2C13%2C31%2C5%2C41%2C27%2C8%2C14%2C10%5D%5D%5D%2C%5B%5B10%2C1%5D%2C%5B%5B1%2C7%2C6%2C9%5D%5D%5D%2C%5B%5B10%2C31%5D%2C%5B%5B1%2C7%2C6%2C9%5D%5D%5D%2C%5B%5B10%2C104%5D%2C%5B%5B1%2C7%2C6%2C9%5D%5D%5D%2C%5B%5B10%2C9%5D%2C%5B%5B1%2C7%2C6%2C9%5D%5D%5D%2C%5B%5B10%2C8%5D%2C%5B%5B1%2C7%2C6%2C9%5D%5D%5D%2C%5B%5B10%2C27%5D%2C%5B%5B1%2C7%2C6%2C9%5D%5D%5D%2C%5B%5B10%2C12%5D%2C%5B%5B1%2C7%2C6%2C9%5D%5D%5D%2C%5B%5B10%2C65%5D%2C%5B%5B1%2C7%2C6%2C9%5D%5D%5D%2C%5B%5B10%2C110%5D%2C%5B%5B1%2C7%2C6%2C9%5D%5D%5D%2C%5B%5B10%2C88%5D%2C%5B%5B1%2C7%2C6%2C9%5D%5D%5D%2C%5B%5B10%2C11%5D%2C%5B%5B1%2C7%2C6%2C9%5D%5D%5D%2C%5B%5B10%2C56%5D%2C%5B%5B1%2C7%2C6%2C9%5D%5D%5D%2C%5B%5B10%2C55%5D%2C%5B%5B1%2C7%2C6%2C9%5D%5D%5D%2C%5B%5B10%2C96%5D%2C%5B%5B1%2C7%2C6%2C9%5D%5D%5D%2C%5B%5B10%2C10%5D%2C%5B%5B1%2C7%2C6%2C9%5D%5D%5D%2C%5B%5B10%2C122%5D%2C%5B%5B1%2C7%2C6%2C9%5D%5D%5D%2C%5B%5B10%2C72%5D%2C%5B%5B1%2C7%2C6%2C9%5D%5D%5D%2C%5B%5B10%2C71%5D%2C%5B%5B1%2C7%2C6%2C9%5D%5D%5D%2C%5B%5B10%2C64%5D%2C%5B%5B1%2C7%2C6%2C9%5D%5D%5D%2C%5B%5B10%2C113%5D%2C%5B%5B1%2C7%2C6%2C9%5D%5D%5D%2C%5B%5B10%2C139%5D%2C%5B%5B1%2C7%2C6%2C9%5D%5D%5D%2C%5B%5B10%2C150%5D%2C%5B%5B1%2C7%2C6%2C9%5D%5D%5D%2C%5B%5B10%2C169%5D%2C%5B%5B1%2C7%2C6%2C9%5D%5D%5D%2C%5B%5B10%2C165%5D%2C%5B%5B1%2C7%2C6%2C9%5D%5D%5D%2C%5B%5B10%2C151%5D%2C%5B%5B1%2C7%2C6%2C9%5D%5D%5D%2C%5B%5B10%2C163%5D%2C%5B%5B1%2C7%2C6%2C9%5D%5D%5D%2C%5B%5B10%2C32%5D%2C%5B%5B1%2C7%2C6%2C9%5D%5D%5D%2C%5B%5B10%2C16%5D%2C%5B%5B1%2C7%2C6%2C9%5D%5D%5D%2C%5B%5B10%2C108%5D%2C%5B%5B1%2C7%2C6%2C9%5D%5D%5D%2C%5B%5B10%2C100%5D%2C%5B%5B1%2C7%2C6%2C9%5D%5D%5D%2C%5B%5B1%2C1%5D%2C%5B%5B1%2C5%2C14%2C38%2C19%2C29%2C34%2C4%2C12%2C11%2C6%2C30%2C43%2C40%2C42%2C16%2C10%2C7%5D%5D%5D%2C%5B%5B1%2C31%5D%2C%5B%5B1%2C5%2C14%2C38%2C19%2C29%2C34%2C4%2C12%2C11%2C6%2C30%2C43%2C40%2C42%2C16%2C10%2C7%5D%5D%5D%2C%5B%5B1%2C104%5D%2C%5B%5B1%2C5%2C14%2C38%2C19%2C29%2C34%2C4%2C12%2C11%2C6%2C30%2C43%2C40%2C42%2C16%2C10%2C7%5D%5D%5D%2C%5B%5B1%2C9%5D%2C%5B%5B1%2C5%2C14%2C38%2C19%2C29%2C34%2C4%2C12%2C11%2C6%2C30%2C43%2C40%2C42%2C16%2C10%2C7%5D%5D%5D%2C%5B%5B1%2C8%5D%2C%5B%5B1%2C5%2C14%2C38%2C19%2C29%2C34%2C4%2C12%2C11%2C6%2C30%2C43%2C40%2C42%2C16%2C10%2C7%5D%5D%5D%2C%5B%5B1%2C27%5D%2C%5B%5B1%2C5%2C14%2C38%2C19%2C29%2C34%2C4%2C12%2C11%2C6%2C30%2C43%2C40%2C42%2C16%2C10%2C7%5D%5D%5D%2C%5B%5B1%2C12%5D%2C%5B%5B1%2C5%2C14%2C38%2C19%2C29%2C34%2C4%2C12%2C11%2C6%2C30%2C43%2C40%2C42%2C16%2C10%2C7%5D%5D%5D%2C%5B%5B1%2C65%5D%2C%5B%5B1%2C5%2C14%2C38%2C19%2C29%2C34%2C4%2C12%2C11%2C6%2C30%2C43%2C40%2C42%2C16%2C10%2C7%5D%5D%5D%2C%5B%5B1%2C110%5D%2C%5B%5B1%2C5%2C14%2C38%2C19%2C29%2C34%2C4%2C12%2C11%2C6%2C30%2C43%2C40%2C42%2C16%2C10%2C7%5D%5D%5D%2C%5B%5B1%2C88%5D%2C%5B%5B1%2C5%2C14%2C38%2C19%2C29%2C34%2C4%2C12%2C11%2C6%2C30%2C43%2C40%2C42%2C16%2C10%2C7%5D%5D%5D%2C%5B%5B1%2C11%5D%2C%5B%5B1%2C5%2C14%2C38%2C19%2C29%2C34%2C4%2C12%2C11%2C6%2C30%2C43%2C40%2C42%2C16%2C10%2C7%5D%5D%5D%2C%5B%5B1%2C56%5D%2C%5B%5B1%2C5%2C14%2C38%2C19%2C29%2C34%2C4%2C12%2C11%2C6%2C30%2C43%2C40%2C42%2C16%2C10%2C7%5D%5D%5D%2C%5B%5B1%2C55%5D%2C%5B%5B1%2C5%2C14%2C38%2C19%2C29%2C34%2C4%2C12%2C11%2C6%2C30%2C43%2C40%2C42%2C16%2C10%2C7%5D%5D%5D%2C%5B%5B1%2C96%5D%2C%5B%5B1%2C5%2C14%2C38%2C19%2C29%2C34%2C4%2C12%2C11%2C6%2C30%2C43%2C40%2C42%2C16%2C10%2C7%5D%5D%5D%2C%5B%5B1%2C10%5D%2C%5B%5B1%2C5%2C14%2C38%2C19%2C29%2C34%2C4%2C12%2C11%2C6%2C30%2C43%2C40%2C42%2C16%2C10%2C7%5D%5D%5D%2C%5B%5B1%2C122%5D%2C%5B%5B1%2C5%2C14%2C38%2C19%2C29%2C34%2C4%2C12%2C11%2C6%2C30%2C43%2C40%2C42%2C16%2C10%2C7%5D%5D%5D%2C%5B%5B1%2C72%5D%2C%5B%5B1%2C5%2C14%2C38%2C19%2C29%2C34%2C4%2C12%2C11%2C6%2C30%2C43%2C40%2C42%2C16%2C10%2C7%5D%5D%5D%2C%5B%5B1%2C71%5D%2C%5B%5B1%2C5%2C14%2C38%2C19%2C29%2C34%2C4%2C12%2C11%2C6%2C30%2C43%2C40%2C42%2C16%2C10%2C7%5D%5D%5D%2C%5B%5B1%2C64%5D%2C%5B%5B1%2C5%2C14%2C38%2C19%2C29%2C34%2C4%2C12%2C11%2C6%2C30%2C43%2C40%2C42%2C16%2C10%2C7%5D%5D%5D%2C%5B%5B1%2C113%5D%2C%5B%5B1%2C5%2C14%2C38%2C19%2C29%2C34%2C4%2C12%2C11%2C6%2C30%2C43%2C40%2C42%2C16%2C10%2C7%5D%5D%5D%2C%5B%5B1%2C139%5D%2C%5B%5B1%2C5%2C14%2C38%2C19%2C29%2C34%2C4%2C12%2C11%2C6%2C30%2C43%2C40%2C42%2C16%2C10%2C7%5D%5D%5D%2C%5B%5B1%2C150%5D%2C%5B%5B1%2C5%2C14%2C38%2C19%2C29%2C34%2C4%2C12%2C11%2C6%2C30%2C43%2C40%2C42%2C16%2C10%2C7%5D%5D%5D%2C%5B%5B1%2C169%5D%2C%5B%5B1%2C5%2C14%2C38%2C19%2C29%2C34%2C4%2C12%2C11%2C6%2C30%2C43%2C40%2C42%2C16%2C10%2C7%5D%5D%5D%2C%5B%5B1%2C165%5D%2C%5B%5B1%2C5%2C14%2C38%2C19%2C29%2C34%2C4%2C12%2C11%2C6%2C30%2C43%2C40%2C42%2C16%2C10%2C7%5D%5D%5D%2C%5B%5B1%2C151%5D%2C%5B%5B1%2C5%2C14%2C38%2C19%2C29%2C34%2C4%2C12%2C11%2C6%2C30%2C43%2C40%2C42%2C16%2C10%2C7%5D%5D%5D%2C%5B%5B1%2C163%5D%2C%5B%5B1%2C5%2C14%2C38%2C19%2C29%2C34%2C4%2C12%2C11%2C6%2C30%2C43%2C40%2C42%2C16%2C10%2C7%5D%5D%5D%2C%5B%5B1%2C32%5D%2C%5B%5B1%2C5%2C14%2C38%2C19%2C29%2C34%2C4%2C12%2C11%2C6%2C30%2C43%2C40%2C42%2C16%2C10%2C7%5D%5D%5D%2C%5B%5B1%2C16%5D%2C%5B%5B1%2C5%2C14%2C38%2C19%2C29%2C34%2C4%2C12%2C11%2C6%2C30%2C43%2C40%2C42%2C16%2C10%2C7%5D%5D%5D%2C%5B%5B1%2C108%5D%2C%5B%5B1%2C5%2C14%2C38%2C19%2C29%2C34%2C4%2C12%2C11%2C6%2C30%2C43%2C40%2C42%2C16%2C10%2C7%5D%5D%5D%2C%5B%5B1%2C100%5D%2C%5B%5B1%2C5%2C14%2C38%2C19%2C29%2C34%2C4%2C12%2C11%2C6%2C30%2C43%2C40%2C42%2C16%2C10%2C7%5D%5D%5D%2C%5B%5B4%2C1%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B4%2C31%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B4%2C104%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B4%2C9%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B4%2C8%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B4%2C27%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B4%2C12%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B4%2C65%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B4%2C110%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B4%2C88%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B4%2C11%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B4%2C56%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B4%2C55%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B4%2C96%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B4%2C10%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B4%2C122%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B4%2C72%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B4%2C71%5D%2C%5B%5B1%2C3%5D%5D%5D%2C%5B%5B4%2C64%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B4%2C113%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B4%2C139%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B4%2C150%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B4%2C169%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B4%2C165%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B4%2C151%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B4%2C163%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B4%2C32%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B4%2C16%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B4%2C108%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B4%2C100%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B3%2C1%5D%2C%5B%5B1%2C5%2C14%2C4%2C10%2C17%5D%5D%5D%2C%5B%5B3%2C31%5D%2C%5B%5B1%2C5%2C14%2C4%2C10%2C17%5D%5D%5D%2C%5B%5B3%2C104%5D%2C%5B%5B1%2C5%2C14%2C4%2C10%2C17%5D%5D%5D%2C%5B%5B3%2C9%5D%2C%5B%5B1%2C5%2C14%2C4%2C10%2C17%5D%5D%5D%2C%5B%5B3%2C8%5D%2C%5B%5B1%2C5%2C14%2C4%2C10%2C17%5D%5D%5D%2C%5B%5B3%2C27%5D%2C%5B%5B1%2C5%2C14%2C4%2C10%2C17%5D%5D%5D%2C%5B%5B3%2C12%5D%2C%5B%5B1%2C5%2C14%2C4%2C10%2C17%5D%5D%5D%2C%5B%5B3%2C65%5D%2C%5B%5B1%2C5%2C14%2C4%2C10%2C17%5D%5D%5D%2C%5B%5B3%2C110%5D%2C%5B%5B1%2C5%2C14%2C4%2C10%2C17%5D%5D%5D%2C%5B%5B3%2C88%5D%2C%5B%5B1%2C5%2C14%2C4%2C10%2C17%5D%5D%5D%2C%5B%5B3%2C11%5D%2C%5B%5B1%2C5%2C14%2C4%2C10%2C17%5D%5D%5D%2C%5B%5B3%2C56%5D%2C%5B%5B1%2C5%2C14%2C4%2C10%2C17%5D%5D%5D%2C%5B%5B3%2C55%5D%2C%5B%5B1%2C5%2C14%2C4%2C10%2C17%5D%5D%5D%2C%5B%5B3%2C96%5D%2C%5B%5B1%2C5%2C14%2C4%2C10%2C17%5D%5D%5D%2C%5B%5B3%2C10%5D%2C%5B%5B1%2C5%2C14%2C4%2C10%2C17%5D%5D%5D%2C%5B%5B3%2C122%5D%2C%5B%5B1%2C5%2C14%2C4%2C10%2C17%5D%5D%5D%2C%5B%5B3%2C72%5D%2C%5B%5B1%2C5%2C14%2C4%2C10%2C17%5D%5D%5D%2C%5B%5B3%2C71%5D%2C%5B%5B1%2C3%5D%5D%5D%2C%5B%5B3%2C64%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B3%2C113%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B3%2C139%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B3%2C150%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B3%2C169%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B3%2C165%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B3%2C151%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B3%2C163%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B3%2C32%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B3%2C16%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B3%2C108%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B3%2C100%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B2%2C1%5D%2C%5B%5B1%2C5%2C7%2C4%2C13%2C16%2C12%2C18%5D%5D%5D%2C%5B%5B2%2C31%5D%2C%5B%5B1%2C5%2C7%2C4%2C13%2C16%2C12%2C18%5D%5D%5D%2C%5B%5B2%2C104%5D%2C%5B%5B1%2C5%2C7%2C4%2C13%2C16%2C12%2C18%5D%5D%5D%2C%5B%5B2%2C9%5D%2C%5B%5B1%2C5%2C7%2C4%2C13%2C16%2C12%2C18%5D%5D%5D%2C%5B%5B2%2C8%5D%2C%5B%5B1%2C5%2C7%2C4%2C13%2C16%2C12%2C18%5D%5D%5D%2C%5B%5B2%2C27%5D%2C%5B%5B1%2C5%2C7%2C4%2C13%2C16%2C12%2C18%5D%5D%5D%2C%5B%5B2%2C12%5D%2C%5B%5B1%2C5%2C7%2C4%2C13%2C16%2C12%2C18%5D%5D%5D%2C%5B%5B2%2C65%5D%2C%5B%5B1%2C5%2C7%2C4%2C13%2C16%2C12%2C18%5D%5D%5D%2C%5B%5B2%2C110%5D%2C%5B%5B1%2C5%2C7%2C4%2C13%2C16%2C12%2C18%5D%5D%5D%2C%5B%5B2%2C88%5D%2C%5B%5B1%2C5%2C7%2C4%2C13%2C16%2C12%2C18%5D%5D%5D%2C%5B%5B2%2C11%5D%2C%5B%5B1%2C5%2C7%2C4%2C13%2C16%2C12%2C18%5D%5D%5D%2C%5B%5B2%2C56%5D%2C%5B%5B1%2C5%2C7%2C4%2C13%2C16%2C12%2C18%5D%5D%5D%2C%5B%5B2%2C55%5D%2C%5B%5B1%2C5%2C7%2C4%2C13%2C16%2C12%2C18%5D%5D%5D%2C%5B%5B2%2C96%5D%2C%5B%5B1%2C5%2C7%2C4%2C13%2C16%2C12%2C18%5D%5D%5D%2C%5B%5B2%2C10%5D%2C%5B%5B1%2C5%2C7%2C4%2C13%2C16%2C12%2C18%5D%5D%5D%2C%5B%5B2%2C122%5D%2C%5B%5B1%2C5%2C7%2C4%2C13%2C16%2C12%2C18%5D%5D%5D%2C%5B%5B2%2C72%5D%2C%5B%5B1%2C5%2C7%2C4%2C13%2C16%2C12%2C18%5D%5D%5D%2C%5B%5B2%2C71%5D%2C%5B%5B1%2C3%5D%5D%5D%2C%5B%5B2%2C64%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B2%2C113%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B2%2C139%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B2%2C150%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B2%2C169%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B2%2C165%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B2%2C151%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B2%2C163%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B2%2C32%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B2%2C16%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B2%2C108%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%2C%5B%5B2%2C100%5D%2C%5B%5B1%2C3%2C5%2C4%2C7%2C6%2C11%2C19%2C21%2C17%2C15%2C12%2C16%2C20%5D%5D%5D%5D%5D%5D%2Cnull%2Cnull%2C%5B%5B%5B1%2C2%5D%2C%5B10%2C8%2C9%5D%2C%5B%5D%2C%5B%5D%5D%5D%5D%2C%5B2%2C%5C%22${collection}%5C%22%2C%5C%22${category}%5C%22%5D%5D%5D%22%2Cnull%2C%22generic%22%5D%5D%5D&at=AFSRYlx8XZfN8-O-IKASbNBDkB6T%3A1655531200971&"
)

BATCH_ENDPOINT = "https://play.google.com/_/PlayStoreUi/data/batchexecute"
DEFAULT_BUILD_LABEL = "boq_playuiserver_20220612.08_p0"

_BUILD_LABEL: str | None = None
_COUNTRY_SESSIONS: set[str] = set()
_SESSION_LOCK = threading.Lock()
_REQ_ID = 82003
_REQ_ID_LOCK = threading.Lock()
_OPENER: urllib.request.OpenerDirector | None = None
_OPENER_LOCK = threading.Lock()


class FetchError(RuntimeError):
    pass


class PlayRateLimiter:
    """Small global rate limiter shared by Google Play page requests."""

    def __init__(self, requests_per_second: float = config.PLAY_REQUESTS_PER_SECOND) -> None:
        self._interval = 1.0 / requests_per_second
        self._lock = threading.Lock()
        self._next_at = time.monotonic()

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            wait_for = self._next_at - now
            if wait_for > 0:
                time.sleep(wait_for)
            self._next_at = max(now, self._next_at) + self._interval


RATE_LIMITER = PlayRateLimiter()


def _backoff_seconds(attempt: int, exc: Exception) -> float:
    if isinstance(exc, urllib.error.HTTPError) and exc.code in {403, 429, 500, 502, 503, 504}:
        seconds = float(2 ** (attempt + 2))
    else:
        seconds = 1.0 * (2 ** attempt)
    return seconds + random.uniform(0, 0.5)


def _accept_language(country: str | None) -> str:
    if not country:
        return "en-US,en;q=0.9"
    lang = config.play_language(country)
    if lang.lower().startswith("en"):
        return "en-US,en;q=0.9"
    base = lang.split("-")[0]
    if base == lang:
        return f"{lang},en;q=0.8"
    return f"{lang},{base};q=0.9,en;q=0.8"


def _http_get_text(
    url: str,
    timeout: int = config.PLAY_FEED_TIMEOUT,
    retries: int = config.PLAY_FEED_RETRIES,
    accept_language: str | None = None,
) -> str:
    last_error: Exception | None = None
    for attempt in range(retries):
        try:
            RATE_LIMITER.wait()
            request = urllib.request.Request(
                url,
                headers={
                    "User-Agent": USER_AGENT,
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Accept-Language": accept_language or "en-US,en;q=0.9",
                    "Cache-Control": "no-cache",
                },
            )
            with _get_opener().open(request, timeout=timeout) as response:
                return response.read().decode("utf-8", errors="replace")
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
            last_error = exc
            time.sleep(_backoff_seconds(attempt, exc))
    raise FetchError(f"failed to fetch {url}: {last_error}")


def _get_opener() -> urllib.request.OpenerDirector:
    global _OPENER
    if _OPENER is None:
        with _OPENER_LOCK:
            if _OPENER is None:
                jar = http.cookiejar.CookieJar()
                _OPENER = urllib.request.build_opener(
                    urllib.request.HTTPCookieProcessor(jar)
                )
    return _OPENER


def _http_post(url: str, body: str, timeout: int = config.PLAY_FEED_TIMEOUT, retries: int = config.PLAY_FEED_RETRIES) -> str:
    last_error: Exception | None = None
    for attempt in range(retries):
        try:
            RATE_LIMITER.wait()
            request = urllib.request.Request(
                url,
                data=body.encode("utf-8"),
                method="POST",
                headers={
                    "User-Agent": USER_AGENT,
                    "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
                    "Accept": "*/*",
                },
            )
            with _get_opener().open(request, timeout=timeout) as response:
                return response.read().decode("utf-8", errors="replace")
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
            last_error = exc
            time.sleep(_backoff_seconds(attempt, exc))
    raise FetchError(f"failed to post {url}: {last_error}")


def _extract_build_label(html: str) -> str | None:
    match = re.search(r'cfb2h":"([^"]+)"', html)
    return match.group(1) if match else None


def _remember_build_label(html: str) -> None:
    global _BUILD_LABEL
    label = _extract_build_label(html)
    if label:
        _BUILD_LABEL = label


def _next_req_id() -> int:
    global _REQ_ID
    with _REQ_ID_LOCK:
        _REQ_ID += 1
        return _REQ_ID


def _batch_body(num: int, collection: str, category: str) -> str:
    return (
        BATCH_BODY_TEMPLATE.replace("${num}", str(num))
        .replace("${collection}", collection)
        .replace("${category}", category)
    )


def _parse_batch_response(text: str) -> list:
    lines = text.split("\n")
    if len(lines) < 4:
        raise FetchError("unexpected Google Play batchexecute response")
    input_data = json.loads(lines[3])
    payload = json.loads(input_data[0][2])
    return _path_get(payload, [0, 1, 0, 28, 0]) or []


def _batch_fetch(country: str, chart_type: str, category_id: str, top_n: int) -> list:
    global _BUILD_LABEL
    if _BUILD_LABEL is None:
        _BUILD_LABEL = DEFAULT_BUILD_LABEL
    collection = config.PLAY_COLLECTIONS[chart_type]
    batch_category = "APPLICATION" if category_id == "all" else category_id
    hl = urllib.parse.quote(config.play_language(country))
    body = _batch_body(top_n, collection, batch_category)
    url = (
        f"{BATCH_ENDPOINT}?rpcids=vyAe2&source-path=%2Fstore%2Fapps"
        "&f.sid=-4178618388443751758"
        f"&bl={urllib.parse.quote(_BUILD_LABEL)}"
        "&authuser=0&soc-app=121&soc-platform=1&soc-device=1"
        f"&_reqid={_next_req_id()}&rt=c&hl={hl}&gl={country}"
    )
    response = _http_post(url, body)
    app_list = _parse_batch_response(response)
    if app_list:
        return app_list
    # The build label may have changed; refresh it once and retry.
    _BUILD_LABEL = None
    html = _http_get_text(chart_url(country, "free", "all"), accept_language=_accept_language(country))
    _remember_build_label(html)
    url = re.sub(r"&bl=[^&]+", f"&bl={urllib.parse.quote(_BUILD_LABEL)}", url)
    response = _http_post(url, body)
    return _parse_batch_response(response)


def _ensure_country_session(country: str) -> list:
    """Prime cookies/build label and return an embedded list if Google serves one."""
    if country in _COUNTRY_SESSIONS:
        return []
    with _SESSION_LOCK:
        if country in _COUNTRY_SESSIONS:
            return []
        html = _http_get_text(chart_url(country, "free", "all"), accept_language=_accept_language(country))
        _remember_build_label(html)
        app_list = find_app_list(parse_page(html))
        _COUNTRY_SESSIONS.add(country)
        return app_list


def _path_get(node, path: list[int]):
    for key in path:
        if isinstance(node, dict):
            if key not in node:
                return None
            node = node[key]
        elif isinstance(node, list):
            if key >= len(node):
                return None
            node = node[key]
        else:
            return None
    return node


def parse_page(html: str) -> dict:
    """Parse AF_initDataCallback blocks into a dict keyed by ds:*."""
    parsed: dict[str, object] = {}
    for match in CALLBACK_RE.findall(html):
        key_match = KEY_RE.search(match)
        value_match = VALUE_RE.search(match)
        if not key_match or not value_match:
            continue
        raw = value_match.group(1).strip()
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            LOGGER.debug("skipping unparseable callback %s", key_match.group(1))
            continue
        parsed[key_match.group(1)] = value
    return parsed


def _looks_like_app(item) -> bool:
    app_id = _path_get(item, [12, 0])
    title = _path_get(item, [2])
    developer = _path_get(item, [4, 0, 0, 0])
    icon = _path_get(item, [1, 1, 0, 3, 2])
    return (
        isinstance(app_id, str)
        and "." in app_id
        and isinstance(title, str)
        and isinstance(developer, str)
        and isinstance(icon, str)
    )


def _collect_candidate_lists(node, candidates: list[tuple[int, list]]) -> None:
    if isinstance(node, list):
        scored = sum(1 for item in node if _looks_like_app(item))
        if scored >= 3:
            candidates.append((scored, node))
        for child in node:
            _collect_candidate_lists(child, candidates)
    elif isinstance(node, dict):
        for child in node.values():
            _collect_candidate_lists(child, candidates)


def find_app_list(parsed: dict) -> list:
    """Locate the ranked app list embedded in a Play Store collection page."""
    candidates: list[tuple[int, list]] = []
    for value in parsed.values():
        _collect_candidate_lists(value, candidates)
    if not candidates:
        return []
    candidates.sort(key=lambda item: -item[0])
    return candidates[0][1]


def _parse_price(price_text) -> tuple[float | None, str | None]:
    if price_text is None:
        return 0.0, None
    text = str(price_text).strip().replace("\u00a0", "").replace("\u202f", "").replace(" ", "")
    if not text or not any(ch.isdigit() for ch in text):
        # Covers localized "Free" labels such as "Free", "無料", "무료", "Kostenlos", "مجاني".
        return 0.0, None
    match = re.search(r"([0-9][0-9.,]*)", text)
    if not match:
        return None, None
    num = match.group(1)
    if "," in num and "." in num:
        # Rightmost separator is the decimal point ("1.299,50" vs "1,299.50").
        if num.rfind(",") > num.rfind("."):
            num = num.replace(".", "").replace(",", ".")
        else:
            num = num.replace(",", "")
    elif "," in num:
        if re.search(r",\d{1,2}$", num):
            num = num.replace(",", ".")
        else:
            num = num.replace(",", "")
    return float(num), None


def _parse_variant_a(item) -> dict | None:
    app_id = _path_get(item, [12, 0])
    title = _path_get(item, [2])
    if not isinstance(app_id, str) or not isinstance(title, str):
        return None
    price_text = _path_get(item, [7, 0, 3, 2, 1, 0, 2])
    currency = _path_get(item, [7, 0, 3, 2, 1, 0, 1])
    price_amount, price_currency = _parse_price(price_text)
    if price_currency is None and isinstance(currency, str):
        price_currency = currency
    return {
        "app_id": app_id,
        "name": title,
        "developer": _path_get(item, [4, 0, 0, 0]),
        "icon_url": _path_get(item, [1, 1, 0, 3, 2]),
        "price_amount": price_amount,
        "currency": price_currency,
        "rating": _path_get(item, [6, 0, 2, 1, 1]),
        "rating_count": None,
    }


def _parse_variant_b(item) -> dict | None:
    app_id = _path_get(item, [0, 0, 0])
    title = _path_get(item, [0, 3])
    if not isinstance(app_id, str) or not isinstance(title, str):
        return None
    price_micros = _path_get(item, [0, 8, 1, 0, 0])
    currency = _path_get(item, [0, 8, 1, 0, 1])
    if isinstance(price_micros, (int, float)):
        price_amount = round(price_micros / 1_000_000, 2)
    else:
        price_amount = 0.0
    return {
        "app_id": app_id,
        "name": title,
        "developer": _path_get(item, [0, 14]),
        "icon_url": _path_get(item, [0, 1, 3, 2]),
        "price_amount": price_amount,
        "currency": currency if isinstance(currency, str) else None,
        "rating": _path_get(item, [0, 4, 1]),
        "rating_count": None,
    }


def parse_app_item(item, rank: int) -> dict:
    parsed = _parse_variant_a(item) or _parse_variant_b(item)
    if parsed is None:
        raise FetchError("unsupported Google Play app entry structure")
    parsed["rank"] = rank
    if not parsed.get("name"):
        parsed["name"] = f"App {parsed['app_id']}"
    return parsed


def select_play_categories() -> list[dict]:
    selected = [{"id": "all", "name": "总榜"}]
    selected.extend(
        {"id": category_id, "name": config.play_category_display_name(category_id)}
        for category_id in config.PLAY_APP_CATEGORY_IDS
    )
    selected.append({"id": "GAME", "name": "游戏"})
    selected.extend(
        {"id": category_id, "name": config.play_category_display_name(category_id)}
        for category_id in config.PLAY_GAME_SUBCATEGORY_IDS
    )
    return selected


def chart_url(country: str, chart_type: str, category_id: str) -> str:
    collection = config.PLAY_COLLECTIONS[chart_type]
    if category_id and category_id != "all":
        base = f"{PLAY_URL}/category/{category_id}/collection/{collection}"
    else:
        base = f"{PLAY_URL}/collection/{collection}"
    hl = urllib.parse.quote(config.play_language(country))
    return f"{base}?hl={hl}&gl={country}"


def fetch_chart(
    country: str,
    chart_type: str,
    category: dict,
    top_n: int = config.TOP_N,
) -> list[dict]:
    # 预热请求固定抓的是 free/all，只有当次请求恰为 free/all 时才能复用它返回的内嵌列表，
    # 否则会把免费总榜当成别的榜单（付费榜/分类榜）写进库。
    priming_chart = chart_type == "free" and category["id"] == "all"
    try:
        app_list = _ensure_country_session(country) if priming_chart else []
    except FetchError:
        app_list = []
    if not app_list:
        app_list = _batch_fetch(country, chart_type, category["id"], top_n)
    if not app_list:
        raise FetchError(
            f"no app list found for {country}/{chart_type}/{category['id']}"
        )
    return [
        parse_app_item(item, index + 1)
        for index, item in enumerate(app_list[:top_n])
    ]


def _fetch_one(country: str, chart_type: str, category: dict, top_n: int) -> dict:
    entries = fetch_chart(country, chart_type, category, top_n=top_n)
    return {
        "country": country,
        "chart_type": chart_type,
        "category": category,
        "entries": entries,
    }


def fetch_day(
    date: str,
    db_path: Path = config.DB_PATH,
    regions: list[str] | None = None,
    charts: list[str] | None = None,
    top_n: int = config.TOP_N,
    force: bool = False,
    country_codes: set[str] | None = None,
) -> dict:
    """Fetch daily Google Play snapshots for configured regions/charts."""
    db.init_db(db_path)
    region_keys = regions or list(config.REGIONS.keys())
    chart_keys = charts or list(config.CHART_TYPES.keys())
    countries = [c for c in config.iter_countries() if c.region in region_keys]
    if country_codes is not None:
        countries = [c for c in countries if c.code in country_codes]
    conn = db.connect(db_path)

    # 当天完整度判断：所有 国家×榜单 组合都已有快照（或达到 90%）且未强制更新，则跳过
    if not force:
        expected = len(countries) * len(chart_keys)
        covered = db.count_covered_country_charts(
            conn, date, [c.code for c in countries], chart_keys, store="play"
        )
        if expected and covered >= expected * 0.9:
            LOGGER.info(
                "Google Play: date %s already complete (%s/%s country-chart pairs). Skipping fetch.",
                date,
                covered,
                expected,
            )
            conn.close()
            return {
                "date": date,
                "skipped": True,
                "reason": f"already complete ({covered}/{expected} country-chart pairs)",
                "countries": len(countries),
                "feeds_total": covered,
                "feeds_ok": covered,
                "feeds_failed": [],
                "entries_total": 0,
                "saved_snapshots": covered,
            }

    try:
        db.clear_play_snapshots(conn, date, [c.code for c in countries], chart_keys)
    finally:
        conn.close()

    stats = {
        "date": date,
        "regions": region_keys,
        "charts": chart_keys,
        "countries": len(countries),
        "feeds_total": 0,
        "feeds_ok": 0,
        "feeds_failed": [],
        "entries_total": 0,
        "saved_snapshots": 0,
    }
    fetched_at = datetime.now().astimezone().isoformat(timespec="seconds")
    categories = select_play_categories()

    for country in countries:
        # Long-tail storefronts are collected at the overall level only.
        country_categories = categories if country.core else [{"id": "all", "name": "总榜"}]
        tasks = [
            (country.code, chart_type, category, top_n)
            for chart_type in chart_keys
            for category in country_categories
        ]
        stats["feeds_total"] += len(tasks)
        snapshots: list[tuple[str, str, str, str, list[dict]]] = []
        with ThreadPoolExecutor(max_workers=config.PLAY_WORKERS) as executor:
            futures = [executor.submit(_fetch_one, *task) for task in tasks]
            for future in as_completed(futures):
                try:
                    result = future.result()
                    snapshots.append(
                        (
                            result["country"],
                            result["chart_type"],
                            result["category"]["id"],
                            result["category"]["name"],
                            result["entries"],
                        )
                    )
                    stats["feeds_ok"] += 1
                    stats["entries_total"] += len(result["entries"])
                except Exception as exc:  # noqa: BLE001 - keep going per feed
                    LOGGER.warning("google play feed failed: %s", exc)
                    stats["feeds_failed"].append(str(exc))

        conn = db.connect(db_path)
        try:
            with conn:
                for country_code, chart_type, category_id, category_name, entries in snapshots:
                    db.replace_play_snapshot(
                        conn,
                        date,
                        country.region,
                        country_code,
                        chart_type,
                        category_id,
                        category_name,
                        entries,
                        fetched_at,
                    )
                    stats["saved_snapshots"] += 1
        finally:
            conn.close()

    return stats


_TAG_RE = re.compile(r"<[^>]+>")
_BR_RE = re.compile(r"<(?:br\s*/?|/p\s*)>", re.IGNORECASE)
_MULTI_NL_RE = re.compile(r"\n{3,}")


def _clean_play_html(raw: str | None) -> str:
    """Convert Play Store description HTML fragments to clean plain text."""
    if not raw or not isinstance(raw, str):
        return ""
    text = _BR_RE.sub("\n", raw)
    text = _TAG_RE.sub("", text)
    text = html.unescape(text)
    lines = [line.rstrip() for line in text.splitlines()]
    return _MULTI_NL_RE.sub("\n\n", "\n".join(lines)).strip()


def _extract_play_genres(raw_genres) -> list[str]:
    """Extract readable genre names from Play ds:5 meta[79]."""
    out: list[str] = []
    if not isinstance(raw_genres, list):
        return out
    for group in raw_genres:
        if isinstance(group, list):
            for entry in group:
                if isinstance(entry, list) and entry and isinstance(entry[0], str):
                    name = entry[0].strip()
                    if name and name not in out:
                        out.append(name)
                elif isinstance(entry, str) and entry.strip():
                    # Ignore raw uppercase ID if we already have display name
                    continue
    return out


def _extract_developer_id(meta) -> str:
    """Extract Play developer homepage ID from ds:5 meta[68]."""
    dev_url = _path_get(meta, [68, 1, 4, 2])
    if not isinstance(dev_url, str) or not dev_url:
        return ""
    parsed_url = urllib.parse.urlparse(dev_url)
    ids = urllib.parse.parse_qs(parsed_url.query).get("id")
    if ids and ids[0]:
        return str(ids[0])
    return ""


def _extract_privacy_policy(meta) -> str:
    """Extract Play privacy policy URL from ds:5 meta[99]."""
    url = _path_get(meta, [99, 0, 5, 2])
    if isinstance(url, str) and url.startswith(("http://", "https://")):
        return url
    return ""


def _extract_histogram(meta) -> list[int]:
    """Extract 1★..5★ rating counts from ds:5 meta[51][1]."""
    raw = _path_get(meta, [51, 1])
    if not isinstance(raw, list) or len(raw) < 6:
        return []
    counts: list[int] = []
    has_any = False
    for star in range(1, 6):
        entry = raw[star]
        if isinstance(entry, list) and len(entry) >= 2 and entry[1] is not None:
            try:
                counts.append(int(entry[1]))
                has_any = True
            except (TypeError, ValueError):
                counts.append(0)
        elif isinstance(entry, (int, float)) and not isinstance(entry, bool):
            counts.append(int(entry))
            has_any = True
        else:
            counts.append(0)
    return counts if has_any else []


def parse_app_detail(parsed: dict, package_name: str, country: str = "us") -> dict:
    """Parse Google Play Store app details from AF_initDataCallback blocks."""
    cc = (country or "us").lower()
    lang = config.play_language(cc)
    store_url = (
        f"https://play.google.com/store/apps/details"
        f"?id={urllib.parse.quote(package_name)}&hl={lang}&gl={cc}"
    )

    ds5 = parsed.get("ds:5")
    meta = _path_get(ds5, [1, 2]) if isinstance(ds5, list) else None
    if not isinstance(meta, list):
        raise FetchError(f"app details not found for {package_name} ({cc})")

    screenshots: list[str] = []
    raw_shots = _path_get(meta, [78, 0])
    if isinstance(raw_shots, list):
        for item in raw_shots:
            url = _path_get(item, [3, 2])
            if isinstance(url, str) and url.startswith("http") and url not in screenshots:
                screenshots.append(url)

    min_sdk_ver = _path_get(meta, [140, 1, 1, 0, 0, 1])
    min_os = f"Android {min_sdk_ver}+" if min_sdk_ver else None

    rating_val = _path_get(meta, [51, 0, 1])
    rating_count_val = _path_get(meta, [51, 2, 1])
    short_desc = _clean_play_html(_path_get(meta, [73, 0, 1]))
    raw_ad = _path_get(meta, [48, 0])

    return {
        "store": "play",
        "app_id": package_name,
        "bundle_id": package_name,
        "name": _path_get(meta, [0, 0]) or package_name,
        "developer": _path_get(meta, [37, 0]) or _path_get(meta, [68, 0]),
        "developer_id": _extract_developer_id(meta),
        "icon_url": _path_get(meta, [95, 0, 3, 2]),
        "summary": short_desc,
        "short_description": short_desc,
        "description": _clean_play_html(_path_get(meta, [72, 0, 1])),
        "release_notes": _clean_play_html(_path_get(meta, [144, 1, 1])),
        "screenshots": screenshots,
        "ipad_screenshots": [],
        "version": _path_get(meta, [140, 0, 0, 0]),
        "updated_at": _path_get(meta, [145, 0, 0]),
        "release_date": _path_get(meta, [10, 0]),
        "installs": _path_get(meta, [13, 0]),
        "real_installs": _path_get(meta, [13, 2]),
        "content_rating": _path_get(meta, [9, 0]),
        "iap_range": _path_get(meta, [19, 0]),
        "ad_supported": bool(raw_ad),
        "genres": _extract_play_genres(_path_get(meta, [79])),
        "min_os": min_os,
        "rating": round(float(rating_val), 2) if rating_val is not None else None,
        "rating_count": int(rating_count_val) if rating_count_val is not None else None,
        "histogram": _extract_histogram(meta),
        "seller_url": _path_get(meta, [69, 0, 5, 2]),
        "developer_email": _path_get(meta, [69, 1, 0]),
        "privacy_policy_url": _extract_privacy_policy(meta),
        "store_url": store_url,
    }


def fetch_app_detail(package_name: str, country: str = "us") -> dict:
    """Fetch live Google Play Store app details for a single package."""
    cc = (country or "us").lower()
    lang = config.play_language(cc)
    url = (
        f"https://play.google.com/store/apps/details"
        f"?id={urllib.parse.quote(package_name)}&hl={lang}&gl={cc}"
    )
    html_text = _http_get_text(
        url,
        timeout=15,
        retries=2,
        accept_language=_accept_language(cc),
    )
    parsed = parse_page(html_text)
    return parse_app_detail(parsed, package_name, country=cc)


def fetch_app_detail_with_fallback(
    package_name: str,
    fallback_country: str = "us",
) -> tuple[dict, str]:
    """Fetch Play details in en/us first, falling back to the package's ranking country."""
    try:
        return fetch_app_detail(package_name, country="us"), "us"
    except FetchError:
        fb = (fallback_country or "").lower()
        if fb and fb != "us":
            return fetch_app_detail(package_name, country=fb), fb
        raise


def enrich_play_metadata(
    conn,
    date: str,
    budget: int = 1200,
    stale_days: int = 7,
    workers: int = config.PLAY_WORKERS,
    max_seconds: float = 540.0,
) -> list[dict]:
    """Incrementally fetch Google Play detail metadata for ranked packages on `date`."""
    from datetime import date as date_type
    from datetime import timedelta, timezone

    if budget <= 0:
        return []

    rows = conn.execute(
        """
        SELECT r.package_name, s.country, s.category_id, r.rank_no
        FROM play_rankings r
        JOIN play_snapshots s ON s.id = r.snapshot_id
        WHERE s.date = ?
        """,
        (date,),
    ).fetchall()
    if not rows:
        return []

    candidates_map: dict[str, dict] = {}
    for row in rows:
        pkg = str(row[0] or "")
        if not pkg:
            continue
        country = str(row[1] or "").lower()
        cat_id = str(row[2] or "")
        rank_no = int(row[3]) if row[3] is not None else 999
        is_core = country in config.CORE_COUNTRY_CODES
        if is_core and cat_id in ("all", "GAME"):
            tier = 0
        elif is_core:
            tier = 1
        else:
            tier = 2

        entry = candidates_map.get(pkg)
        if entry is None:
            candidates_map[pkg] = {
                "tier": tier,
                "best_rank": rank_no,
                "fallback_country": country or "us",
                "fallback_rank": config.meta_country_rank(country),
            }
        else:
            if tier < entry["tier"]:
                entry["tier"] = tier
            if rank_no < entry["best_rank"]:
                entry["best_rank"] = rank_no
            c_rank = config.meta_country_rank(country)
            if c_rank < entry["fallback_rank"]:
                entry["fallback_rank"] = c_rank
                entry["fallback_country"] = country or "us"

    existing_map: dict[str, tuple[str, str, str]] = {}
    for row in conn.execute(
        "SELECT app_id, snapshot_date, description, installs FROM app_metadata WHERE store = 'play'"
    ).fetchall():
        existing_map[str(row[0])] = (
            str(row[1] or ""),
            str(row[2] or ""),
            str(row[3] or ""),
        )

    cutoff = (date_type.fromisoformat(date) - timedelta(days=stale_days)).isoformat()
    to_fetch: list[tuple[tuple[int, int, int, str], str, str]] = []
    for pkg, info in candidates_map.items():
        ex = existing_map.get(pkg)
        if ex is None:
            is_new = True
        else:
            ex_date, ex_desc, ex_installs = ex
            if not ex_desc and not ex_installs:
                is_new = True
            elif ex_date and ex_date >= cutoff:
                continue
            else:
                is_new = False
        sort_key = (0 if is_new else 1, info["tier"], info["best_rank"], pkg)
        to_fetch.append((sort_key, pkg, info["fallback_country"]))

    to_fetch.sort(key=lambda item: item[0])
    selected = to_fetch[:budget]
    if not selected:
        return []

    worker_count = max(1, workers)
    batch_size = worker_count * 4
    deadline = time.monotonic() + max_seconds
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    enriched: list[dict] = []

    def _fetch_one_detail(pkg: str, fallback_country: str) -> tuple[str, dict | None, str, Exception | None]:
        try:
            detail, actual_country = fetch_app_detail_with_fallback(pkg, fallback_country=fallback_country)
            return pkg, detail, actual_country, None
        except Exception as exc:  # noqa: BLE001 - single package failure must not abort batch
            return pkg, None, fallback_country, exc

    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        for start in range(0, len(selected), batch_size):
            if time.monotonic() >= deadline:
                LOGGER.info(
                    "Play metadata enrichment hit soft deadline (%.0fs); enriched %d/%d",
                    max_seconds,
                    len(enriched),
                    len(selected),
                )
                break
            chunk = selected[start : start + batch_size]
            futures = [
                executor.submit(_fetch_one_detail, pkg, fb_country)
                for _key, pkg, fb_country in chunk
            ]
            batch_records: list[dict] = []
            for future in as_completed(futures):
                pkg, detail, actual_country, err = future.result()
                if err is not None or detail is None:
                    LOGGER.warning("play detail fetch failed for %s: %s", pkg, err)
                    continue
                genres = detail.get("genres") or []
                rec = {
                    "app_id": pkg,
                    "store": "play",
                    "name": detail.get("name") or pkg,
                    "bundle_id": pkg,
                    "artist_id": detail.get("developer_id") or "",
                    "artist_name": detail.get("developer") or "",
                    "seller_name": "",
                    "seller_url": detail.get("seller_url") or "",
                    "short_description": detail.get("short_description") or "",
                    "description": detail.get("description") or "",
                    "support_email": detail.get("developer_email") or "",
                    "privacy_policy_url": detail.get("privacy_policy_url") or "",
                    "rating_count": detail.get("rating_count"),
                    "histogram": detail.get("histogram") or [],
                    "installs": detail.get("installs") or "",
                    "real_installs": detail.get("real_installs"),
                    "iap_range": detail.get("iap_range") or "",
                    "ad_supported": detail.get("ad_supported"),
                    "release_date": detail.get("release_date") or "",
                    "current_version_release_date": detail.get("updated_at") or "",
                    "version": detail.get("version") or "",
                    "release_notes": detail.get("release_notes") or "",
                    "content_advisory_rating": detail.get("content_rating") or "",
                    "primary_genre_name": genres[0] if genres else "",
                    "genres": genres,
                    "genre_ids": [],
                    "source_country": actual_country,
                    "snapshot_date": date,
                    "updated_at": now_iso,
                }
                batch_records.append(db.normalize_app_meta_record(rec))

            if batch_records:
                with conn:
                    for rec in batch_records:
                        db.upsert_canonical_app_metadata(conn, rec)
                enriched.extend(batch_records)

    return enriched
