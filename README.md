# Amazon Best Sellers Scraper 🛒

A Python web scraper that collects all 100 best-selling products across every category on **Amazon UK**, saving the results to a structured CSV file for easy analysis.

---

## Features

- Scrapes the **top 100 best sellers** for every product category on Amazon UK
- Captures key product details: rank, title, URL, price, rating, and review count
- Exports all data to a **CSV file** for easy use in Excel, pandas, or any data tool
- Handles pagination automatically — no manual page-turning required

---

## Requirements

- Python 3.7+
- [Requests](https://pypi.org/project/requests/)
- [Beautiful Soup 4](https://pypi.org/project/beautifulsoup4/)
- [lxml](https://pypi.org/project/lxml/) *(HTML parser)*

Install all dependencies with:

```bash
pip install requests beautifulsoup4 lxml
```

---

## Installation

```bash
git clone https://github.com/kirtanparikh/amazon_best_sellers_scraper.git
cd amazon_best_sellers_scraper
pip install requests beautifulsoup4 lxml
```

---

## Usage

```bash
python scraper.py
```

The script will:
1. Fetch the list of all top-level categories from the Amazon UK Best Sellers page
2. Iterate through each category and scrape up to 100 products across multiple pages
3. Save the results to `best_sellers.csv` in the current directory

---

## Output

Results are saved to `best_sellers.csv` with the following columns:

| Column        | Description                              |
|---------------|------------------------------------------|
| `rank`        | Best-seller rank within the category     |
| `title`       | Product title                            |
| `url`         | Direct link to the product page          |
| `price`       | Listed price (e.g. `£12.99`)             |
| `rating`      | Average star rating (e.g. `4.5`)         |
| `reviews`     | Number of customer reviews               |
| `category`    | Amazon category name                     |

### Example rows

```
rank,title,url,price,rating,reviews,category
1,Echo Dot (5th Gen),https://www.amazon.co.uk/...,£21.99,4.7,125000,Electronics
2,Kindle Paperwhite,https://www.amazon.co.uk/...,£139.99,4.6,89000,Electronics
```

---

## Notes

> **Disclaimer:** This scraper is intended for personal, educational, and research purposes only. Please review [Amazon's Conditions of Use](https://www.amazon.co.uk/gp/help/customer/display.html?nodeId=201909000) before running it. Excessive requests may result in your IP being temporarily blocked. Consider adding polite delays between requests.

- Amazon's page structure may change over time, which could break selectors — open an issue if you notice something is broken.
- A rotating proxy or a respectful `time.sleep()` between requests is recommended to avoid rate-limiting.

---

## License

This project is licensed under the [MIT License](LICENSE).

