# 🏠 Idealista Scraper (Selenium-based)

This project scrapes real estate listings from Idealista using Selenium and stores results in:

- CSV files (per machine)
- PostgreSQL database

Supports:
- Pagination
- Resume via checkpoint
- Multi-machine distributed scraping
- Basic anti-block handling

---

# ⚙️ Requirements

- Python 3.9+
- Google Chrome installed
- ChromeDriver (matching your Chrome version)
- PostgreSQL (optional but recommended)

---

# 🧰 Installation (Windows)

## 1. Clone repository

``` Windows Powershell
git clone https://github.com/triasailor/idealista_project.git
cd idealista_project

## 2. Create python virtual environment

python -m venv idealenv
idealenv\Scripts\activate

"(idealenv)" should show up before command prompt to show that you are working
inside virtual environment

## 3. Install dependencies

pip install -r requirements.txt

## 4. PostgreSQL Setup

Download

Download from https://www.postgresql.org/download/ for Windows

Create database
(psql prompt)
CREATE DATABASE idealista;

Table creation
(inside idealista database)

CREATE TABLE idealista_listings_v2 (
    id BIGINT PRIMARY KEY,
    province TEXT,
    municipality TEXT,
    price TEXT,
    surface TEXT,
    title TEXT,
    type TEXT,
    year TEXT,
    consumption TEXT,
    emissions TEXT,
    url TEXT
);

! Ensure your DB and postgres obey the following hardcoded parameters in crawl_final.py : PG_DSN = "host=localhost port=5432 dbname=idealista user=postgres password=postgres".

### 5. Multi-Machine Setup

Each machine runs the same code but uses a different folder :

machine1/
machine2/
machine3/
machine4/

Each folder should contain :

municipality_sale_urls.txt   ← input (REQUIRED)
municipalities_done.txt      ← auto-created
checkpoint_page.json         ← auto-created
spain_results.csv            ← output

Set machine ID

Hardcode in idealista_pipe/idealista_pipe/crawl_final.py
MACHINE_PATH = os.path.join(PROJECT_ROOT, "machineX")
where X= 1,2,3, or 4 based on your team plan!
Each machine works with different input data so it's important not 
to scrape the same things! So talk with your teammate before scraping!

### 6. Running the scraper

(from /idealista_pipe directory)

python -m idealista_pipe.crawl_final

When first running captcha will show up. Solve it and press enter on powershell.

The scraper automatically resumes from :

machineX/checkpoint_page.json

### 7. ⚠️ Notes

Scraping speed is intentionally slow to reduce blocking

If blocked:

the script applies cooldown automatically after user input

then resumes

Use different IPs per machine for best performance

### 8. 📦 Output

Each machine produces:

machineX/spain_results.csv

and inserts into PostgreSQL if enabled.

### 9. ⚠️ Disclaimer

This project is for educational purposes only.

Respect Idealista’s terms of service and use responsibly.