"""Turn a free-text job location into a country name."""
import re

COUNTRIES = {
    "India": ["india", "bengaluru", "bangalore", "pune", "mumbai", "hyderabad", "chennai",
              "delhi", "new delhi", "gurgaon", "gurugram", "noida", "kolkata", "ahmedabad",
              "kochi", "jaipur", "chandigarh", "coimbatore", "thiruvananthapuram", "indore"],
    "USA": ["united states", "usa", "u.s.", "us-remote", "remote us", "remote - us", "new york",
            "san francisco", "seattle", "austin", "boston", "chicago", "los angeles",
            "denver", "atlanta", "washington, dc", "miami", "dallas", "houston",
            "san jose", "palo alto", "mountain view", "menlo park", "portland", "pittsburgh",
            "philadelphia", "salt lake city", "raleigh", "nashville", "phoenix", "minneapolis"],
    "UK": ["united kingdom", "uk", "england", "scotland", "wales", "london", "manchester",
           "edinburgh", "cambridge, uk", "bristol", "leeds", "glasgow", "birmingham, uk"],
    "Canada": ["canada", "toronto", "vancouver", "montreal", "montréal", "ottawa", "calgary",
               "waterloo", "edmonton", "ontario", "british columbia", "quebec"],
    "Germany": ["germany", "deutschland", "berlin", "munich", "münchen", "hamburg",
                "frankfurt", "cologne", "köln", "stuttgart", "düsseldorf"],
    "Ireland": ["ireland", "dublin", "cork"],
    "Netherlands": ["netherlands", "amsterdam", "rotterdam", "utrecht"],
    "Singapore": ["singapore"],
    "Australia": ["australia", "sydney", "melbourne", "brisbane"],
    "UAE": ["united arab emirates", "uae", "dubai", "abu dhabi"],
}

US_STATES = ("AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT "
             "NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC").split()
US_STATE_RE = re.compile(r",\s*(" + "|".join(US_STATES) + r")\b")

ISO = {"in": "India", "us": "USA", "gb": "UK", "uk": "UK", "ca": "Canada", "de": "Germany",
       "ie": "Ireland", "nl": "Netherlands", "sg": "Singapore", "au": "Australia", "ae": "UAE",
       # ISO-3, as amazon.jobs sends them
       "ind": "India", "usa": "USA", "gbr": "UK", "can": "Canada", "deu": "Germany", "irl": "Ireland",
       "nld": "Netherlands", "sgp": "Singapore", "aus": "Australia", "are": "UAE"}


def country_of(location: str | None, iso_code: str | None = None) -> str | None:
    if iso_code and iso_code.lower() in ISO:
        return ISO[iso_code.lower()]
    if not location:
        return None
    text = location.lower()
    if US_STATE_RE.search(location):
        return "USA"
    for country, words in COUNTRIES.items():
        for w in words:
            if re.search(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])", text):
                return country
    return None
