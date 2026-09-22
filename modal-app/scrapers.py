"""
Vehicle scrapers for German car listing sites.
Uses Apify actors for mobile.de and AutoScout24.
"""

import httpx
from dataclasses import dataclass
from datetime import datetime
from typing import Optional, Any
import asyncio
import re
import json

from constants import APIFY_ACTORS
from utils import normalize_fuel_type, normalize_transmission, is_phev_model_name, estimate_phev_weighted_co2
from user_agents import get_random_headers

@dataclass
class VehicleData:
    """Parsed vehicle data from a listing."""
    make: str
    model: str
    year: int
    mileage_km: int
    price_eur: int
    fuel_type: str
    transmission: str
    co2_gkm: int
    first_registration_date: datetime
    listing_url: str = ""
    source: str = ""
    title: str = ""
    features: list = None
    attributes: dict = None
    original_url: str = ""
    is_phev: bool = False
    co2_note: str = ""

    def __post_init__(self):
        if self.features is None:
            self.features = []
        if self.attributes is None:
            self.attributes = {}

@dataclass
class ScrapeResult:
    """Result of a scrape operation."""
    success: bool
    data: Optional[VehicleData] = None
    error_type: Optional[str] = None
    error_message: Optional[str] = None
    error_details: Optional[str] = None

def detect_source(url: str) -> str:
    """Detect the source website from URL."""
    url_lower = url.lower()
    if "mobile.de" in url_lower or "suchen.mobile.de" in url_lower:
        return "mobile.de"
    if any(domain in url_lower for domain in [
        "autoscout24.de",
        "autoscout24.nl",
        "autoscout24.be",
        "autoscout24.com",
        "www.autoscout24",
    ]):
        return "autoscout24"
    return "unknown"

def extract_listing_id(url: str, source: str) -> Optional[str]:
    """Extract listing ID from URL."""
    clean_url = url.split("?")[0].rstrip("/")

    if source == "mobile.de":
        if "id=" in url:
            return url.split("id=")[1].split("&")[0]
    elif source == "autoscout24":
        parts = clean_url.split("/")
        if parts:
            return parts[-1]
    return None

def clean_autoscout24_url(url: str) -> str:
    """Clean AutoScout24 URL by removing tracking parameters."""
    return url.split("?")[0]

def normalize_mobile_de_url(url: str) -> str:
    """
    Normalize mobile.de URL to the standard German format.

    Converts various URL formats to the standard German version that Apify expects:
    - https://www.mobile.de/nl/voertuigen/details.html?id=123 -> https://suchen.mobile.de/fahrzeuge/details.html?id=123
    - https://www.mobile.de/fr/vehicules/details.html?id=123 -> https://suchen.mobile.de/fahrzeuge/details.html?id=123
    - https://www.mobile.de/en/vehicles/details.html?id=123 -> https://suchen.mobile.de/fahrzeuge/details.html?id=123
    """
    import re

    listing_id = None
    if "id=" in url:
        listing_id = url.split("id=")[1].split("&")[0]

    if not listing_id:
        return url

    localized_pattern = r'mobile\.de/([a-z]{2})/'
    if re.search(localized_pattern, url):
        normalized_url = f"https://suchen.mobile.de/fahrzeuge/details.html?id={listing_id}"
        print(f"[MOBILE.DE] Normalized URL from localized version: {url} -> {normalized_url}")
        return normalized_url

    return url

async def run_apify_actor(
    actor_id: str,
    input_data: dict,
    token: str,
    timeout: int = 120
) -> dict:
    """
    Run an Apify actor and wait for results.

    Args:
        actor_id: Apify actor ID
        input_data: Input for the actor
        token: Apify API token
        timeout: Timeout in seconds

    Returns:
        Actor run results
    """
    print(f"[APIFY] Starting actor: {actor_id}")
    print(f"[APIFY] Input data: {input_data}")

    async with httpx.AsyncClient() as client:
        start_url = f"https://api.apify.com/v2/acts/{actor_id}/runs"

        response = await client.post(
            start_url,
            params={"token": token},
            json=input_data,
            timeout=30,
        )
        print(f"[APIFY] Start response status: {response.status_code}")
        if response.status_code != 200 and response.status_code != 201:
            print(f"[APIFY] Start response body: {response.text}")
        response.raise_for_status()
        run_data = response.json()
        run_id = run_data["data"]["id"]
        print(f"[APIFY] Actor run started with ID: {run_id}")

        status_url = f"https://api.apify.com/v2/actor-runs/{run_id}"
        start_time = asyncio.get_event_loop().time()

        while True:
            if asyncio.get_event_loop().time() - start_time > timeout:
                raise TimeoutError(f"Actor run timed out after {timeout}s")

            response = await client.get(
                status_url,
                params={"token": token},
                timeout=10,
            )
            response.raise_for_status()
            status_data = response.json()
            status = status_data["data"]["status"]
            print(f"[APIFY] Actor run status: {status}")

            if status == "SUCCEEDED":
                break
            elif status in ["FAILED", "ABORTED", "TIMED-OUT"]:
                print(f"[APIFY] Actor run failed! Full response: {status_data}")
                raise Exception(f"Actor run failed with status: {status}")

            await asyncio.sleep(2)

        dataset_id = status_data["data"]["defaultDatasetId"]
        results_url = f"https://api.apify.com/v2/datasets/{dataset_id}/items"

        response = await client.get(
            results_url,
            params={"token": token},
            timeout=30,
        )
        response.raise_for_status()

        return response.json()

async def scrape_autoscout24_de_direct(url: str) -> ScrapeResult:
    """
    Scrape AutoScout24.de listing directly via HTTP (no Apify).

    Uses __NEXT_DATA__ JSON extraction pattern proven in AutoScout24 NL scraper.

    Args:
        url: AutoScout24.de listing URL

    Returns:
        ScrapeResult with vehicle data or error
    """
    print(f"[AUTOSCOUT24.DE DIRECT] Scraping: {url}")

    clean_url = clean_autoscout24_url(url)

    try:
        headers = get_random_headers()
        headers["Referer"] = "https://www.autoscout24.de/"

        async with httpx.AsyncClient(follow_redirects=True) as client:
            response = await client.get(clean_url, headers=headers, timeout=30.0)

            if response.status_code == 404:
                return ScrapeResult(
                    success=False,
                    error_type="LISTING_OFFLINE",
                    error_message="Listing not found (404).",
                )
            elif response.status_code == 410:
                return ScrapeResult(
                    success=False,
                    error_type="LISTING_OFFLINE",
                    error_message="Listing no longer available (410 Gone).",
                )
            elif response.status_code == 403:
                return ScrapeResult(
                    success=False,
                    error_type="SCRAPER_BLOCKED",
                    error_message="Access blocked (403). Use Apify fallback.",
                )
            elif response.status_code == 429:
                return ScrapeResult(
                    success=False,
                    error_type="RATE_LIMITED",
                    error_message="Rate limited (429). Use Apify fallback.",
                )

            response.raise_for_status()
            html = response.text

        print(f"[AUTOSCOUT24.DE DIRECT] HTTP {response.status_code}, HTML length: {len(html)}")

        match = re.search(
            r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>',
            html,
            re.DOTALL
        )

        if not match:
            match = re.search(
                r'window\.__INITIAL_STATE__\s*=\s*(\{.*?\});',
                html,
                re.DOTALL
            )
            if not match:
                print("[AUTOSCOUT24.DE DIRECT] No __NEXT_DATA__ or __INITIAL_STATE__ found")
                return ScrapeResult(
                    success=False,
                    error_type="PARSE_ERROR",
                    error_message="Could not extract vehicle data from page.",
                    error_details="Tried __NEXT_DATA__ and __INITIAL_STATE__ patterns",
                )

        try:
            json_data = json.loads(match.group(1))
            print("[AUTOSCOUT24.DE DIRECT] Extracted JSON data successfully")

            listing_data = None

            if "props" in json_data:
                page_props = json_data.get("props", {}).get("pageProps", {})

                for key in ["listingDetails", "listing", "vehicleDetails", "vehicle", "data"]:
                    if key in page_props:
                        listing_data = page_props[key]
                        print(f"[AUTOSCOUT24.DE DIRECT] Found listing data in props.pageProps.{key}")
                        break

            if not listing_data:
                for key in ["listing", "vehicle", "data", "pageProps"]:
                    if key in json_data:
                        listing_data = json_data[key]
                        print(f"[AUTOSCOUT24.DE DIRECT] Found listing data in top-level {key}")
                        break

            if not listing_data:
                print(f"[AUTOSCOUT24.DE DIRECT] Available keys: {list(json_data.keys())}")
                if "props" in json_data:
                    pp = json_data["props"].get("pageProps", {})
                    print(f"[AUTOSCOUT24.DE DIRECT] pageProps keys: {list(pp.keys())[:20]}")
                return ScrapeResult(
                    success=False,
                    error_type="PARSE_ERROR",
                    error_message="Could not find listing data in JSON structure.",
                    error_details=f"Available top-level keys: {list(json_data.keys())}",
                )

            vehicle = parse_autoscout24_result(listing_data, clean_url)

            if vehicle.price_eur == 0:
                return ScrapeResult(
                    success=False,
                    error_type="LISTING_SOLD",
                    error_message="Listing appears to be sold or price not available.",
                )

            print(f"[AUTOSCOUT24.DE DIRECT] SUCCESS: {vehicle.make} {vehicle.model}, €{vehicle.price_eur}")
            return ScrapeResult(success=True, data=vehicle)

        except json.JSONDecodeError as e:
            print(f"[AUTOSCOUT24.DE DIRECT] JSON decode error: {e}")
            return ScrapeResult(
                success=False,
                error_type="PARSE_ERROR",
                error_message="Failed to parse JSON data.",
                error_details=str(e),
            )

    except httpx.TimeoutException:
        return ScrapeResult(
            success=False,
            error_type="SCRAPER_TIMEOUT",
            error_message="Request timed out after 30s.",
        )
    except Exception as e:
        import traceback
        error_trace = traceback.format_exc()
        print(f"[AUTOSCOUT24.DE DIRECT] Exception: {e}")
        print(f"[AUTOSCOUT24.DE DIRECT] Traceback: {error_trace}")
        return ScrapeResult(
            success=False,
            error_type="SCRAPER_ERROR",
            error_message="Direct scraping failed.",
            error_details=f"{str(e)} | {error_trace[:500]}",
        )

async def scrape_mobile_de_direct(url: str) -> ScrapeResult:
    """
    Scrape mobile.de listing directly via HTTP (no Apify).

    Tries multiple JSON extraction patterns: __NEXT_DATA__, __INITIAL_STATE__, JSON-LD.

    Args:
        url: mobile.de listing URL

    Returns:
        ScrapeResult with vehicle data or error
    """
    print(f"[MOBILE.DE DIRECT] Scraping: {url}")

    normalized_url = normalize_mobile_de_url(url)

    try:
        headers = get_random_headers()
        headers["Referer"] = "https://suchen.mobile.de/"

        async with httpx.AsyncClient(follow_redirects=True) as client:
            response = await client.get(normalized_url, headers=headers, timeout=30.0)

            if response.status_code == 404:
                return ScrapeResult(
                    success=False,
                    error_type="LISTING_OFFLINE",
                    error_message="Listing not found (404).",
                )
            elif response.status_code == 410:
                return ScrapeResult(
                    success=False,
                    error_type="LISTING_OFFLINE",
                    error_message="Listing no longer available (410 Gone).",
                )
            elif response.status_code == 403:
                return ScrapeResult(
                    success=False,
                    error_type="SCRAPER_BLOCKED",
                    error_message="Access blocked (403). Use Apify fallback.",
                )
            elif response.status_code == 429:
                return ScrapeResult(
                    success=False,
                    error_type="RATE_LIMITED",
                    error_message="Rate limited (429). Use Apify fallback.",
                )

            response.raise_for_status()
            html = response.text

        print(f"[MOBILE.DE DIRECT] HTTP {response.status_code}, HTML length: {len(html)}")

        match = re.search(
            r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>',
            html,
            re.DOTALL
        )

        json_data = None
        extraction_method = None

        if match:
            try:
                json_data = json.loads(match.group(1))
                extraction_method = "__NEXT_DATA__"
                print("[MOBILE.DE DIRECT] Extracted __NEXT_DATA__")
            except json.JSONDecodeError:
                pass

        if not json_data:
            match = re.search(
                r'window\.__INITIAL_STATE__\s*=\s*(\{.*?\});',
                html,
                re.DOTALL
            )
            if match:
                try:
                    json_data = json.loads(match.group(1))
                    extraction_method = "__INITIAL_STATE__"
                    print("[MOBILE.DE DIRECT] Extracted __INITIAL_STATE__")
                except json.JSONDecodeError:
                    pass

        if not json_data:
            matches = re.finditer(
                r'<script type="application/ld\+json">(.*?)</script>',
                html,
                re.DOTALL
            )
            for match in matches:
                try:
                    data = json.loads(match.group(1))
                    if data.get("@type") in ["Car", "Vehicle", "Product", "Offer"]:
                        json_data = data
                        extraction_method = "JSON-LD"
                        print(f"[MOBILE.DE DIRECT] Extracted JSON-LD with @type: {data.get('@type')}")
                        break
                except json.JSONDecodeError:
                    continue

        if not json_data:
            print("[MOBILE.DE DIRECT] No JSON data found with any pattern")
            return ScrapeResult(
                success=False,
                error_type="PARSE_ERROR",
                error_message="Could not extract vehicle data from page.",
                error_details="Tried __NEXT_DATA__, __INITIAL_STATE__, and JSON-LD patterns",
            )

        listing_data = None

        if extraction_method == "__NEXT_DATA__":
            if "props" in json_data:
                page_props = json_data.get("props", {}).get("pageProps", {})
                for key in ["ad", "listing", "vehicle", "data", "adDetails", "classifiedAd"]:
                    if key in page_props:
                        listing_data = page_props[key]
                        print(f"[MOBILE.DE DIRECT] Found data in props.pageProps.{key}")
                        break

        if not listing_data and extraction_method == "__INITIAL_STATE__":
            for key in ["ad", "listing", "vehicle", "classified", "data"]:
                if key in json_data:
                    listing_data = json_data[key]
                    print(f"[MOBILE.DE DIRECT] Found data in {key}")
                    break

        if not listing_data and extraction_method == "JSON-LD":
            if json_data.get("@type") in ["Car", "Vehicle", "Product"]:
                listing_data = json_data
                print("[MOBILE.DE DIRECT] Using JSON-LD data directly")

        if not listing_data:
            for key in ["ad", "listing", "vehicle", "data"]:
                if key in json_data:
                    listing_data = json_data[key]
                    print(f"[MOBILE.DE DIRECT] Found data in top-level {key}")
                    break

        if not listing_data:
            print(f"[MOBILE.DE DIRECT] Available keys: {list(json_data.keys())}")
            return ScrapeResult(
                success=False,
                error_type="PARSE_ERROR",
                error_message="Could not find listing data in JSON structure.",
                error_details=f"Method: {extraction_method}, Keys: {list(json_data.keys())}",
            )

        vehicle = parse_mobile_de_result(listing_data, normalized_url)

        if normalized_url != url:
            vehicle.original_url = url

        if vehicle.price_eur == 0:
            return ScrapeResult(
                success=False,
                error_type="LISTING_SOLD",
                error_message="Listing appears to be sold or price not available.",
            )

        print(f"[MOBILE.DE DIRECT] SUCCESS: {vehicle.make} {vehicle.model}, €{vehicle.price_eur}")
        return ScrapeResult(success=True, data=vehicle)

    except httpx.TimeoutException:
        return ScrapeResult(
            success=False,
            error_type="SCRAPER_TIMEOUT",
            error_message="Request timed out after 30s.",
        )
    except Exception as e:
        import traceback
        error_trace = traceback.format_exc()
        print(f"[MOBILE.DE DIRECT] Exception: {e}")
        print(f"[MOBILE.DE DIRECT] Traceback: {error_trace}")
        return ScrapeResult(
            success=False,
            error_type="SCRAPER_ERROR",
            error_message="Direct scraping failed.",
            error_details=f"{str(e)} | {error_trace[:500]}",
        )

def parse_mobile_de_result(item: dict, url: str) -> VehicleData:
    """Parse mobile.de scraper result into VehicleData."""

    attrs = item.get("attributes", {})
    if isinstance(attrs, str):
        attrs = {}

    def get_attr(keys):
        """Try multiple key variations to find a value in attrs."""
        for key in keys:
            if key in attrs:
                return attrs[key]
            key_lower = key.lower()
            for attr_key, attr_val in attrs.items():
                if attr_key.lower() == key_lower:
                    return attr_val
        return None

    title = item.get("title", "") or item.get("name", "") or ""

    make = "Unknown"
    model = "Unknown"
    if title:
        brands = ["Mercedes-Benz", "BMW", "Audi", "Volkswagen", "VW", "Porsche",
                  "Ford", "Opel", "Skoda", "Seat", "Renault", "Peugeot", "Citroën",
                  "Fiat", "Alfa Romeo", "Volvo", "Toyota", "Honda", "Mazda",
                  "Nissan", "Hyundai", "Kia", "Lexus", "Mini", "Land Rover",
                  "Jaguar", "Jeep", "Tesla", "Chevrolet", "Dodge"]
        for brand in brands:
            if title.lower().startswith(brand.lower()):
                make = brand
                model_part = title[len(brand):].strip()
                stop_words = ["cabrio", "cabriolet", "limousine", "sedan", "wagon",
                             "kombi", "estate", "touring", "avant", "sportback",
                             "coupe", "suv", "roadster", "convertible", "van",
                             "panorama", "xenon", "navi", "automatik", "dsg",
                             "schalter", "benzin", "diesel", "hybrid"]
                model_words = []
                for word in model_part.split():
                    if word.lower() in stop_words:
                        break
                    model_words.append(word)
                    if len(model_words) >= 5:
                        break
                model = " ".join(model_words) if model_words else model_part.split()[0] if model_part.split() else "Unknown"
                break

        if make == "Unknown":
            parts = title.split()
            if len(parts) >= 1:
                make = parts[0]
            if len(parts) >= 2:
                model = " ".join(parts[1:min(5, len(parts))])

    if item.get("brand"):
        make = item.get("brand")
    if item.get("model"):
        model = item.get("model")

    first_reg_str = (
        get_attr(["First Registration", "firstRegistration", "registration"]) or
        item.get("firstRegistration") or
        ""
    )

    first_reg = datetime.now()
    year = datetime.now().year

    if first_reg_str:
        first_reg_str = str(first_reg_str).strip()
        try:
            if "/" in first_reg_str:
                parts = first_reg_str.split("/")
                if len(parts) == 2:
                    if len(parts[0]) == 4:
                        year = int(parts[0])
                        month = int(parts[1])
                    else:
                        month = int(parts[0])
                        year = int(parts[1])
                    first_reg = datetime(year, month, 1)
            elif "-" in first_reg_str:
                parts = first_reg_str.split("-")
                year = int(parts[0])
                month = int(parts[1]) if len(parts) > 1 else 1
                first_reg = datetime(year, month, 1)
        except:
            pass

    mileage_val = (
        get_attr(["Mileage", "mileage", "km"]) or
        item.get("mileage") or
        0
    )
    if isinstance(mileage_val, (int, float)):
        mileage = int(mileage_val)
    else:
        try:
            mileage = int(float(str(mileage_val)))
        except (ValueError, TypeError):
            mileage = int("".join(filter(str.isdigit, str(mileage_val))) or 0)

    price_raw = item.get("price")

    price = 0
    if price_raw is not None:
        price_str = str(price_raw).strip()
        print(f"[MOBILE.DE] Raw price value: {repr(price_raw)}")

        price_str = price_str.replace("€", "").replace("EUR", "").strip()

        if "," in price_str and "." in price_str:
            price_str = price_str.replace(".", "").replace(",", ".")
        elif "," in price_str:
            parts = price_str.split(",")
            if len(parts) == 2 and len(parts[1]) <= 2:
                price_str = price_str.replace(",", ".")
            else:
                price_str = price_str.replace(",", "")
        elif "." in price_str:
            parts = price_str.split(".")
            if len(parts) == 2:
                if len(parts[1]) <= 2:
                    pass
                elif len(parts[1]) == 3:
                    price_str = price_str.replace(".", "")

        if "." in price_str:
            price_str = price_str.split(".")[0]

        digits = "".join(filter(str.isdigit, price_str))

        if digits:
            if len(digits) >= 8:
                half_len = len(digits) // 2
                first_half = digits[:half_len]
                second_half = digits[half_len:half_len*2]
                if first_half == second_half:
                    price = int(first_half)
                else:
                    price = int(digits[:min(6, len(digits))])
            else:
                price = int(digits)

        print(f"[MOBILE.DE] Parsed price: {price}")

    if price < 100 or price > 500000:
        price = 0

    fuel_raw = (
        get_attr(["Fuel", "fuel", "fuelType", "Drive type"]) or
        item.get("fuel") or
        "petrol"
    )
    fuel_type = normalize_fuel_type(str(fuel_raw))
    print(f"[MOBILE.DE] Fuel raw: {fuel_raw} → normalized: {fuel_type}")

    trans_raw = (
        get_attr(["Transmission", "transmission", "gearbox"]) or
        item.get("transmission") or
        "automatic"
    )
    transmission = normalize_transmission(str(trans_raw))

    if len(model.split()) <= 2 and not any(char.isdigit() for char in model):
        engine_size = None
        cubic_capacity = get_attr([
            "Cubic Capacity", "Cubic capacity", "cubic capacity",
            "Hubraum", "hubraum", "Engine Size", "engine size",
            "Displacement", "displacement", "ccm", "cc"
        ])

        if cubic_capacity:
            print(f"[MOBILE.DE] Cubic capacity attribute: {cubic_capacity}")
            cc_str = str(cubic_capacity).lower().replace(",", "").replace(".", "")
            cc_digits = "".join(filter(str.isdigit, cc_str))
            if cc_digits:
                cc = int(cc_digits)
                if cc > 100:
                    liters = cc / 1000
                else:
                    liters = cc
                if liters < 1.1:
                    engine_size = "1.0"
                elif liters < 1.3:
                    engine_size = "1.2"
                elif liters < 1.5:
                    engine_size = "1.4"
                elif liters < 1.7:
                    engine_size = "1.6"
                elif liters < 1.9:
                    engine_size = "1.8"
                elif liters < 2.1:
                    engine_size = "2.0"
                elif liters < 2.3:
                    engine_size = "2.2"
                elif liters < 2.6:
                    engine_size = "2.5"
                elif liters < 2.9:
                    engine_size = "2.8"
                elif liters < 3.1:
                    engine_size = "3.0"
                elif liters < 3.3:
                    engine_size = "3.2"
                elif liters < 3.6:
                    engine_size = "3.5"
                elif liters < 4.1:
                    engine_size = "4.0"
                else:
                    engine_size = f"{liters:.1f}"
                print(f"[MOBILE.DE] Parsed engine size: {cc} cc → {engine_size} L")

        if engine_size:
            if fuel_type == "diesel":
                engine_suffix = "TDI"
            elif fuel_type == "petrol":
                engine_suffix = "TSI"
            else:
                engine_suffix = ""

            original_model = model
            if engine_suffix:
                model = f"{model} {engine_size} {engine_suffix}"
            else:
                model = f"{model} {engine_size}"
            print(f"[MOBILE.DE] Enriched model from '{original_model}' to '{model}' based on actual displacement")
        else:
            print(f"[MOBILE.DE] No cubic capacity found. Available attributes: {list(attrs.keys())}")

    is_phev = False
    co2_note = ""
    if fuel_type == "hybrid":
        is_phev = True
    elif is_phev_model_name(model, make):
        print(f"[MOBILE.DE] Detected PHEV from model name: {model}, overriding fuel to 'hybrid'")
        fuel_type = "hybrid"
        is_phev = True

    default_co2 = {"petrol": 150, "diesel": 130, "electric": 0, "hybrid": 50, "lpg": 140}.get(fuel_type, 150)
    co2 = default_co2
    power_str = get_attr(["Power", "power", "kW"])
    if power_str:
        kw_match = "".join(filter(str.isdigit, str(power_str).split("kW")[0]))
        if kw_match:
            kw = int(kw_match)
            if fuel_type == "diesel":
                co2 = min(250, max(100, int(kw * 1.0)))
            elif fuel_type == "electric":
                co2 = 0
            elif fuel_type == "hybrid":
                co2 = 45
                co2_note = "PHEV CO2 geschat op 45 g/km. Controleer de officiële gewogen CO2 voor exacte BPM."
                print(f"[MOBILE.DE] Estimating PHEV weighted CO2: {co2} g/km")
            else:
                co2 = min(300, max(100, int(kw * 1.3)))

    actual_url = item.get("url", item.get("listingUrl", url))

    return VehicleData(
        make=make,
        model=model,
        year=year,
        mileage_km=mileage,
        price_eur=price,
        fuel_type=fuel_type,
        transmission=transmission,
        co2_gkm=co2,
        first_registration_date=first_reg,
        listing_url=actual_url,
        source="mobile.de",
        title=title or f"{make} {model}",
        features=item.get("features", item.get("equipment", [])),
        attributes=attrs,
        is_phev=is_phev,
        co2_note=co2_note,
    )

def parse_autoscout24_result(item: dict, url: str) -> VehicleData:
    """
    Parse AutoScout24 scraper result into VehicleData.

    Supports two formats:
    1. Apify format: flat structure with brand/model at top level
    2. Direct scraping format: nested structure with vehicle.* and prices.*
    """
    if "vehicle" in item and isinstance(item["vehicle"], dict):
        return _parse_autoscout24_direct(item, url)

    return _parse_autoscout24_apify(item, url)

def _parse_autoscout24_direct(item: dict, url: str) -> VehicleData:
    """Parse AutoScout24 direct scraping format (nested structure)."""
    vehicle = item.get("vehicle", {})
    prices = item.get("prices", {})

    make = vehicle.get("make", "Unknown")
    model = vehicle.get("model", "Unknown")

    variant = vehicle.get("variant", "")
    if variant and len(model.split()) <= 2:
        if variant.lower().startswith(model.lower()):
            model = variant.strip()
        else:
            model = f"{model} {variant}".strip()

    price = prices.get("public", {}).get("priceRaw", 0) or 0
    if not price:
        price = prices.get("dealer", {}).get("priceRaw", 0) or 0

    mileage = 0
    mileage_raw_int = vehicle.get("mileageInKmRaw")
    if isinstance(mileage_raw_int, (int, float)):
        mileage = int(mileage_raw_int)
    else:
        mileage_raw = vehicle.get("mileageInKm", 0)
        if isinstance(mileage_raw, dict):
            mileage_raw = mileage_raw.get("raw", 0)
        if isinstance(mileage_raw, (int, float)):
            mileage = int(mileage_raw)
        else:
            mileage = int("".join(filter(str.isdigit, str(mileage_raw))) or 0)

    first_reg_str = str(vehicle.get("firstRegistrationDate", ""))
    first_reg = datetime.now()
    year = datetime.now().year

    if first_reg_str and first_reg_str != "None":
        try:
            if "/" in first_reg_str:
                parts = first_reg_str.split("/")
                if len(parts) == 2:
                    month = int(parts[0])
                    year = int(parts[1])
                    first_reg = datetime(year, month, 1)
            elif "-" in first_reg_str:
                parts = first_reg_str.split("-")
                year = int(parts[0])
                month = int(parts[1]) if len(parts) > 1 else 1
                first_reg = datetime(year, month, 1)
        except:
            pass

    if vehicle.get("productionYear"):
        try:
            year = int(vehicle.get("productionYear"))
        except:
            pass

    fuel_category = vehicle.get("fuelCategory", "petrol")
    if isinstance(fuel_category, dict):
        fuel_raw = fuel_category.get("formatted", fuel_category.get("raw", "petrol"))
    else:
        fuel_raw = fuel_category
    fuel_type = normalize_fuel_type(str(fuel_raw))
    print(f"[AUTOSCOUT24.DE DIRECT] Fuel raw: {fuel_raw} → normalized: {fuel_type}")

    is_phev = False
    if fuel_type == "hybrid":
        is_phev = True
    elif is_phev_model_name(model, make):
        print(f"[AUTOSCOUT24.DE DIRECT] Detected PHEV from model name: {model}, overriding fuel to 'hybrid'")
        fuel_type = "hybrid"
        is_phev = True

    trans_raw = vehicle.get("transmissionType", "automatic")
    transmission = normalize_transmission(str(trans_raw))

    co2 = 0
    co2_note = ""
    co2_found = False

    default_co2 = {
        "petrol": 150, "diesel": 130, "electric": 0,
        "hybrid": 50, "lpg": 140,
    }.get(fuel_type, 150)

    for co2_field in ["rawCo2EmissionCombinedWeighted", "co2EmissionWeightedCombined",
                       "co2EmissionWeighted", "rawCo2EmissionWeighted"]:
        co2_weighted_data = vehicle.get(co2_field)
        if co2_weighted_data:
            raw_val = co2_weighted_data.get("raw") if isinstance(co2_weighted_data, dict) else co2_weighted_data
            if raw_val and str(raw_val) != "None":
                try:
                    co2 = int(raw_val)
                    if 0 <= co2 <= 400:
                        co2_found = True
                        print(f"[AUTOSCOUT24.DE DIRECT] Using weighted CO2 from {co2_field}: {co2}")
                        break
                except (ValueError, TypeError):
                    pass

    if not co2_found:
        co2_data = vehicle.get("co2emissionInGramPerKmWithFallback", {})
        if isinstance(co2_data, dict):
            co2_raw = co2_data.get("raw")
            if co2_raw and co2_raw != "None":
                try:
                    parsed_co2 = int(co2_raw)
                    if 0 <= parsed_co2 <= 400:
                        co2 = parsed_co2
                        co2_found = True
                except (ValueError, TypeError):
                    pass

    if not co2_found:
        co2_alt = vehicle.get("co2emissionInGramPerKm", {})
        if isinstance(co2_alt, dict):
            raw_val = co2_alt.get("raw")
            if raw_val and str(raw_val) != "None":
                try:
                    parsed_co2 = int(raw_val)
                    if 0 <= parsed_co2 <= 400:
                        co2 = parsed_co2
                        co2_found = True
                except (ValueError, TypeError):
                    pass

    if is_phev and co2_found and co2 > 100:
        co2_depleted = co2
        electric_range = 50
        for range_field in ["rawElectricRange", "electricRange", "electricRangeInKm"]:
            range_data = vehicle.get(range_field)
            if range_data:
                raw_val = range_data.get("raw") if isinstance(range_data, dict) else range_data
                if raw_val and str(raw_val) != "None":
                    try:
                        electric_range = int(float(str(raw_val)))
                        if electric_range > 0:
                            print(f"[AUTOSCOUT24.DE DIRECT] Electric range from {range_field}: {electric_range} km")
                            break
                    except (ValueError, TypeError):
                        pass

        co2 = estimate_phev_weighted_co2(co2_depleted, electric_range)
        co2_note = (f"PHEV gewogen CO2 geschat op {co2} g/km (WLTP utility factor, "
                    f"bereik {electric_range} km, ICE-only {co2_depleted} g/km). "
                    f"Controleer de officiële gewogen CO2 voor exacte BPM.")
        print(f"[AUTOSCOUT24.DE DIRECT] PHEV: CO2 {co2_depleted} → weighted estimate {co2} g/km (range {electric_range} km)")

    if not co2_found:
        co2 = default_co2
        power_kw_str = str(vehicle.get("powerInKw", ""))
        kw_digits = "".join(filter(str.isdigit, power_kw_str.split()[0] if power_kw_str.split() else power_kw_str))
        if kw_digits:
            kw = int(kw_digits)
            if fuel_type == "diesel":
                co2 = min(250, max(100, int(kw * 1.0)))
            elif fuel_type == "electric":
                co2 = 0
            elif fuel_type == "hybrid":
                co2 = 45
                co2_note = "PHEV CO2 geschat op 45 g/km (geen exacte data beschikbaar). Controleer de officiële gewogen CO2 voor exacte BPM."
                print(f"[AUTOSCOUT24.DE DIRECT] Estimating PHEV weighted CO2: {co2} g/km")
            else:
                co2 = min(300, max(100, int(kw * 1.3)))

    title = item.get("imgAltText", f"{make} {model}")

    equipment = vehicle.get("equipment", [])
    if isinstance(equipment, list):
        features = equipment
    else:
        features = []

    return VehicleData(
        make=make,
        model=model,
        year=year,
        mileage_km=mileage,
        price_eur=price,
        fuel_type=fuel_type,
        transmission=transmission,
        co2_gkm=co2,
        first_registration_date=first_reg,
        listing_url=url,
        source="autoscout24.de",
        title=title,
        features=features,
        attributes=vehicle,
        is_phev=is_phev,
        co2_note=co2_note,
    )

def _parse_autoscout24_apify(item: dict, url: str) -> VehicleData:
    """Parse AutoScout24 Apify format (flat structure)."""
    attrs = item.get("attributes", {})
    if isinstance(attrs, str):
        attrs = {}

    def get_field(keys):
        """Try multiple key variations to find a value."""
        for key in keys:
            if key in item and item[key]:
                return item[key]
            if key in attrs and attrs[key]:
                return attrs[key]
            key_lower = key.lower()
            for d in [item, attrs]:
                for k, v in d.items():
                    if k.lower() == key_lower and v:
                        return v
        return None

    make = get_field(["make", "brand", "Brand", "Make", "manufacturer"]) or "Unknown"
    model = get_field(["model", "modelLine", "Model", "ModelLine"]) or "Unknown"

    title = get_field(["title", "name", "Title", "Name"]) or ""
    if (make == "Unknown" or model == "Unknown") and title:
        brands = ["Mercedes-Benz", "BMW", "Audi", "Volkswagen", "VW", "Porsche",
                  "Ford", "Opel", "Skoda", "Seat", "Renault", "Peugeot", "Citroën",
                  "Fiat", "Alfa Romeo", "Volvo", "Toyota", "Honda", "Mazda",
                  "Nissan", "Hyundai", "Kia", "Lexus", "Mini", "Land Rover",
                  "Jaguar", "Jeep", "Tesla", "Chevrolet", "Dodge"]
        for brand in brands:
            if title.lower().startswith(brand.lower()):
                if make == "Unknown":
                    make = brand
                if model == "Unknown":
                    model_part = title[len(brand):].strip()
                    model_words = model_part.split()[:3]
                    model = " ".join(model_words)
                break
        if make == "Unknown" and title:
            parts = title.split()
            if len(parts) >= 1:
                make = parts[0]
            if len(parts) >= 2 and model == "Unknown":
                model = " ".join(parts[1:3])

    first_reg_str = get_field([
        "firstRegistration", "registration", "firstReg",
        "First Registration", "Registration", "year"
    ]) or ""
    first_reg = datetime.now()
    year = datetime.now().year

    if first_reg_str:
        try:
            first_reg_str = str(first_reg_str).strip()
            if "/" in first_reg_str:
                parts = first_reg_str.split("/")
                if len(parts) == 2:
                    if len(parts[0]) == 4:
                        year = int(parts[0])
                        month = int(parts[1])
                    else:
                        month = int(parts[0])
                        year = int(parts[1])
                    first_reg = datetime(year, month, 1)
            elif "-" in first_reg_str:
                parts = first_reg_str.split("-")
                if len(parts) >= 2:
                    first_reg = datetime(int(parts[0]), int(parts[1]), 1)
                    year = int(parts[0])
            elif first_reg_str.isdigit() and len(first_reg_str) == 4:
                year = int(first_reg_str)
                first_reg = datetime(year, 1, 1)
        except:
            pass

    year_field = get_field(["year", "Year", "productionYear"])
    if year_field:
        try:
            year = int(str(year_field).strip())
        except:
            pass

    mileage_val = get_field([
        "mileage", "km", "mileageInKm", "Mileage", "Km",
        "kilometerstand", "kilometers"
    ]) or 0
    if isinstance(mileage_val, dict):
        mileage_val = mileage_val.get("raw", 0)
    if isinstance(mileage_val, (int, float)):
        mileage = int(mileage_val)
    else:
        mileage_str = str(mileage_val)
        try:
            mileage = int(float(mileage_str))
        except (ValueError, TypeError):
            mileage = int("".join(filter(str.isdigit, mileage_str)) or 0)

    price = 0
    price_obj = item.get("price")
    if isinstance(price_obj, dict):
        total_obj = price_obj.get("total", {})
        if isinstance(total_obj, dict):
            price = total_obj.get("amount", 0)
            if price:
                price = int(price)
        if not price:
            price = price_obj.get("amount", price_obj.get("value", 0))
            if price:
                price = int(price)
    elif price_obj:
        price_str = str(price_obj)
        price_str = price_str.replace("€", "").replace(" ", "").strip()
        if "." in price_str and "," not in price_str:
            parts = price_str.split(".")
            if len(parts) == 2 and len(parts[1]) == 3:
                price_str = price_str.replace(".", "")
        price_str = price_str.split(",")[0]
        price = int("".join(filter(str.isdigit, price_str)) or 0)

    if not price:
        price_val = get_field([
            "priceInEur", "priceNumeric", "Price", "priceEur", "askingPrice"
        ]) or "0"
        price_str = str(price_val)
        price_str = price_str.replace("€", "").replace(" ", "").strip()
        if "." in price_str and "," not in price_str:
            parts = price_str.split(".")
            if len(parts) == 2 and len(parts[1]) == 3:
                price_str = price_str.replace(".", "")
        price_str = price_str.split(",")[0]
        price = int("".join(filter(str.isdigit, price_str)) or 0)

    if price < 100 or price > 500000:
        price = 0

    fuel_raw = get_field([
        "fuelType", "fuel", "Fuel", "FuelType", "Kraftstoff"
    ]) or "petrol"
    fuel_type = normalize_fuel_type(str(fuel_raw))
    print(f"[AUTOSCOUT24.DE APIFY] Fuel raw: {fuel_raw} → normalized: {fuel_type}")

    is_phev = False
    if fuel_type == "hybrid":
        is_phev = True
    elif is_phev_model_name(model, make):
        print(f"[AUTOSCOUT24.DE APIFY] Detected PHEV from model name: {model}, overriding fuel to 'hybrid'")
        fuel_type = "hybrid"
        is_phev = True

    trans_raw = get_field([
        "transmission", "gearbox", "Transmission", "Gearbox", "Getriebe"
    ]) or "automatic"
    transmission = normalize_transmission(str(trans_raw))

    co2_val = get_field([
        "co2Emission", "co2", "emissionsCO2", "CO2", "Co2",
        "co2_gkm", "emissionCO2", "CO₂ emissions"
    ])
    if not co2_val and attrs:
        for key in attrs.keys():
            if "co2" in key.lower() or "co₂" in key.lower():
                co2_val = attrs[key]
                break

    co2 = 0
    co2_note = ""
    co2_found = False
    default_co2 = {"petrol": 150, "diesel": 130, "electric": 0, "hybrid": 50, "lpg": 140}.get(fuel_type, 150)

    if co2_val:
        co2_str = str(co2_val)
        if co2_str and co2_str != "None":
            digits = "".join(filter(str.isdigit, co2_str.split()[0] if co2_str.split() else co2_str))
            if digits:
                parsed_co2 = int(digits)
                if 0 <= parsed_co2 <= 400:
                    co2 = parsed_co2
                    co2_found = True

    if is_phev and co2_found and co2 > 100:
        co2_depleted = co2
        co2 = estimate_phev_weighted_co2(co2_depleted, 50)
        co2_note = (f"PHEV gewogen CO2 geschat op {co2} g/km (WLTP utility factor, "
                    f"ICE-only {co2_depleted} g/km). "
                    f"Controleer de officiële gewogen CO2 voor exacte BPM.")
        print(f"[AUTOSCOUT24.DE APIFY] PHEV: CO2 {co2_depleted} → weighted estimate {co2} g/km")

    if not co2_found:
        co2 = default_co2
        power_val = get_field(["power", "kw", "powerKw", "Power", "Kw"])
        if power_val:
            kw_str = str(power_val)
            kw_digits = "".join(filter(str.isdigit, kw_str.split("kW")[0]))
            if kw_digits:
                kw = int(kw_digits)
                if fuel_type == "diesel":
                    co2 = min(250, max(100, int(kw * 1.0)))
                elif fuel_type == "electric":
                    co2 = 0
                elif fuel_type == "hybrid":
                    co2 = 45
                    co2_note = "PHEV CO2 geschat op 45 g/km (geen exacte data beschikbaar). Controleer de officiële gewogen CO2 voor exacte BPM."
                else:
                    co2 = min(300, max(100, int(kw * 1.3)))

    if not title:
        title = f"{make} {model}"

    return VehicleData(
        make=make,
        model=model,
        year=year,
        mileage_km=mileage,
        price_eur=price,
        fuel_type=fuel_type,
        transmission=transmission,
        co2_gkm=co2,
        first_registration_date=first_reg,
        listing_url=url,
        source="autoscout24.de",
        title=title,
        features=item.get("features", item.get("equipment", [])),
        attributes=attrs if isinstance(attrs, dict) else {},
        is_phev=is_phev,
        co2_note=co2_note,
    )

async def scrape_mobile_de_apify(url: str, apify_token: str) -> ScrapeResult:
    """
    Scrape mobile.de listing via Apify actor (fallback method).

    Args:
        url: mobile.de listing URL
        apify_token: Apify API token

    Returns:
        ScrapeResult with vehicle data or error
    """
    print(f"[MOBILE.DE APIFY] Scraping via Apify: {url}")

    actor_id = APIFY_ACTORS["mobile_de"]
    normalized_url = normalize_mobile_de_url(url)
    url_was_normalized = normalized_url != url

    input_data = {
        "automaticPaging": True,
        "searchCategory": "Car",
        "searchPageURLMaxItems": 1,
        "searchPageURLs": [normalized_url],
    }

    print(f"[MOBILE.DE APIFY] Using actor: {actor_id}")
    print(f"[MOBILE.DE APIFY] Normalized URL: {normalized_url}")

    try:
        results = await run_apify_actor(actor_id, input_data, apify_token)

        if not results:
            return ScrapeResult(
                success=False,
                error_type="LISTING_OFFLINE",
                error_message="Listing not found or no longer available.",
            )

        vehicle = parse_mobile_de_result(results[0], normalized_url)

        if url_was_normalized:
            vehicle.original_url = url

        if vehicle.price_eur == 0:
            return ScrapeResult(
                success=False,
                error_type="LISTING_SOLD",
                error_message="Listing appears to be sold or price not available.",
            )

        return ScrapeResult(success=True, data=vehicle)

    except TimeoutError as e:
        return ScrapeResult(
            success=False,
            error_type="SCRAPER_TIMEOUT",
            error_message="Apify actor timed out. Please try again.",
            error_details=str(e),
        )
    except Exception as e:
        import traceback
        error_trace = traceback.format_exc()
        print(f"[MOBILE.DE APIFY] Exception: {e}")
        print(f"[MOBILE.DE APIFY] Traceback: {error_trace}")
        return ScrapeResult(
            success=False,
            error_type="SCRAPER_ERROR",
            error_message="Apify scraping failed.",
            error_details=f"{str(e)} | {error_trace[:500]}",
        )

async def scrape_autoscout24_de_apify(url: str, apify_token: str) -> ScrapeResult:
    """
    Scrape AutoScout24.de listing via Apify actor (fallback method).

    Args:
        url: AutoScout24.de listing URL
        apify_token: Apify API token

    Returns:
        ScrapeResult with vehicle data or error
    """
    print(f"[AUTOSCOUT24.DE APIFY] Scraping via Apify: {url}")

    actor_id = APIFY_ACTORS["autoscout24"]
    clean_url = clean_autoscout24_url(url)

    input_data = {
        "startUrls": [clean_url],
        "maxItems": 1,
    }

    print(f"[AUTOSCOUT24.DE APIFY] Using actor: {actor_id}")
    print(f"[AUTOSCOUT24.DE APIFY] Clean URL: {clean_url}")

    try:
        results = await run_apify_actor(actor_id, input_data, apify_token)

        if not results:
            return ScrapeResult(
                success=False,
                error_type="LISTING_OFFLINE",
                error_message="Listing not found or no longer available.",
            )

        vehicle = parse_autoscout24_result(results[0], clean_url)

        if vehicle.price_eur == 0:
            return ScrapeResult(
                success=False,
                error_type="LISTING_SOLD",
                error_message="Listing appears to be sold or price not available.",
            )

        return ScrapeResult(success=True, data=vehicle)

    except TimeoutError as e:
        return ScrapeResult(
            success=False,
            error_type="SCRAPER_TIMEOUT",
            error_message="Apify actor timed out. Please try again.",
            error_details=str(e),
        )
    except Exception as e:
        import traceback
        error_trace = traceback.format_exc()
        print(f"[AUTOSCOUT24.DE APIFY] Exception: {e}")
        print(f"[AUTOSCOUT24.DE APIFY] Traceback: {error_trace}")
        return ScrapeResult(
            success=False,
            error_type="SCRAPER_ERROR",
            error_message="Apify scraping failed.",
            error_details=f"{str(e)} | {error_trace[:500]}",
        )

async def scrape_vehicle(url: str, apify_token: str) -> ScrapeResult:
    """
    Scrape a vehicle listing with direct HTTP (primary) and Apify fallback.

    Strategy:
    1. Try direct HTTP scraping first (fast, free)
    2. If direct fails (except LISTING_OFFLINE), fall back to Apify
    3. LISTING_OFFLINE errors don't trigger fallback (listing truly offline)

    Args:
        url: URL of the listing
        apify_token: Apify API token

    Returns:
        ScrapeResult with vehicle data or error
    """
    source = detect_source(url)

    if source == "unknown":
        return ScrapeResult(
            success=False,
            error_type="INVALID_URL",
            error_message="URL not supported. Use mobile.de or AutoScout24 (any domain).",
        )

    listing_id = extract_listing_id(url, source)

    if not listing_id:
        return ScrapeResult(
            success=False,
            error_type="INVALID_URL",
            error_message="Could not extract listing ID from URL.",
        )

    from constants import USE_DIRECT_SCRAPING

    if source == "mobile.de":
        if USE_DIRECT_SCRAPING:
            print("[SCRAPER] Trying mobile.de direct HTTP scraping...")
            result = await scrape_mobile_de_direct(url)

            if result.success:
                print("[SCRAPER] Direct scraping SUCCESS")
                return result

            if result.error_type == "LISTING_OFFLINE":
                print("[SCRAPER] Listing offline, no fallback")
                return result

            print(f"[SCRAPER] Direct scraping failed ({result.error_type}), trying Apify fallback...")
        else:
            print("[SCRAPER] Direct scraping disabled, using Apify only")

        result = await scrape_mobile_de_apify(url, apify_token)
        return result

    elif source == "autoscout24":
        if USE_DIRECT_SCRAPING:
            print("[SCRAPER] Trying AutoScout24.de direct HTTP scraping...")
            result = await scrape_autoscout24_de_direct(url)

            if result.success:
                print("[SCRAPER] Direct scraping SUCCESS")
                return result

            if result.error_type == "LISTING_OFFLINE":
                print("[SCRAPER] Listing offline, no fallback")
                return result

            print(f"[SCRAPER] Direct scraping failed ({result.error_type}), trying Apify fallback...")
        else:
            print("[SCRAPER] Direct scraping disabled, using Apify only")

        result = await scrape_autoscout24_de_apify(url, apify_token)
        return result

    else:
        return ScrapeResult(
            success=False,
            error_type="INVALID_URL",
            error_message=f"Unknown source: {source}",
        )

def vehicle_to_dict(vehicle: VehicleData) -> dict:
    """Convert VehicleData to dictionary for JSON serialization."""
    result = {
        "make": vehicle.make,
        "model": vehicle.model,
        "year": vehicle.year,
        "mileage_km": vehicle.mileage_km,
        "price_eur": vehicle.price_eur,
        "fuelType": vehicle.fuel_type,
        "transmission": vehicle.transmission,
        "co2_gkm": vehicle.co2_gkm,
        "firstRegistrationDate": vehicle.first_registration_date.isoformat(),
        "listingUrl": vehicle.listing_url,
        "source": vehicle.source,
        "title": vehicle.title,
        "features": vehicle.features,
        "attributes": vehicle.attributes,
        "isPhev": vehicle.is_phev,
    }
    if vehicle.co2_note:
        result["co2Note"] = vehicle.co2_note
    if vehicle.original_url:
        result["originalUrl"] = vehicle.original_url
        result["urlWasNormalized"] = True
    return result
