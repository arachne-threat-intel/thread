import re

from threadcomponents.constants import REST_IGNORED, REST_SUCCESS, UID
from threadcomponents.helpers.ip_address import check_if_public_ip
from threadcomponents.managers.base_manager import ReportEntityManager

_DOMAIN_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_DOMAIN_DOT = r"(?:\.|\[\.\]|\(\.\)|\[dot\]|\(dot\))"
_DOMAIN_IN_TEXT = re.compile(
    r"""(?:^|[\s("'`“‘<])"""
    rf"((?:{_DOMAIN_LABEL}{_DOMAIN_DOT})+[a-z]{{2,63}})"
    r"""(?=[.,;:!?)}\]>"'`”’]*(?:\s|$))""",
    re.IGNORECASE | re.ASCII,
)

_URL_IN_TEXT = re.compile(
    r"\b(?P<scheme>https?|hxxps?)\s*(?::|\[\s*:\s*\]|\(\s*:\s*\))"
    r'\s*/\s*/\s*(?P<body>[^\s<>"“”]+)',
    re.IGNORECASE,
)
_URL_SEPARATOR_SPACES = re.compile(r"\s+([./?#=&()[\]:])\s*|([:/?#=&([])\s+")
_URL_PROSE_DELIMITERS = {
    "(": ")",
    "[": "]",
    "{": "}",
    "<": ">",
    '"': '"',
    "'": "'",
    "`": "`",
    "“": "”",
    "‘": "’",
    "❝": "❞",
}
_DEFANGED_DOT = re.compile(r"\[\.\]|\(\.\)|\[dot\]|\(dot\)", re.IGNORECASE)
_IP_IN_TEXT = re.compile(
    r"""(?:^|[\s(\["'“‘<])"""
    rf"((?:[0-9]{{1,3}}{_DOMAIN_DOT}){{3}}[0-9]{{1,3}}|[0-9a-f:]*:[0-9a-f:.]*:[0-9a-f:.]*)"
    r"""(/\d+)?(?=[.,;!?)}\]>"'”’]*(?:\s|$))""",
    re.IGNORECASE | re.ASCII,
)


class IoCManager(ReportEntityManager):
    """Manages business logic and validation for Sentence-IoCs."""

    async def suggest_and_save_ioc(self, request, criteria=None):
        """Function to suggest and save a sentence's indicator-of-compromise text."""
        suggested_ioc_resp = (await self.suggest_ioc(request, criteria=criteria)) or ""
        final_response = suggested_ioc_resp
        ioc_text = None

        if isinstance(suggested_ioc_resp, str):
            ioc_text = criteria["ioc_text"] = suggested_ioc_resp
            final_response = await self.update_ioc(request, criteria=criteria)

        if isinstance(final_response, dict) and final_response.get("success") and ioc_text:
            final_response["ioc_text"] = ioc_text

        return final_response

    async def suggest_ioc(self, request, criteria=None):
        """Function to predict a sentence as an indicator of compromise."""
        default_error = {"error": "Error predicting IoC."}
        sentence_data, _report_id, error = await self.check_edit_sentence_permission(
            request, criteria, default_error, "predict-ioc", strict=True
        )

        if error:
            return error

        text = sentence_data["text"]
        if not text:
            return REST_IGNORED

        # Retain support for IoCs pasted on their own with spaces around URL separators.
        wrappers = " \t\r\n*" + "".join(
            self.web_svc.BULLET_POINTS + self.web_svc.HYPHENS + self.web_svc.QUOTES + self.web_svc.PERIODS
        )
        stripped_text = text.strip(wrappers)
        compact_text = _URL_SEPARATOR_SPACES.sub(lambda match: match[1] or match[2], stripped_text)
        first_url = _URL_IN_TEXT.search(text)
        delimited = first_url and text[first_url.start() - 1 : first_url.start()] in _URL_PROSE_DELIMITERS
        if _URL_IN_TEXT.fullmatch(compact_text) and (not delimited or compact_text != stripped_text):
            text = compact_text

        urls = [self._refang_url(match) for match in _URL_IN_TEXT.finditer(text)]
        text_without_urls = _URL_IN_TEXT.sub(" ", text)
        domains = {self.__refang(match[1].lower()) for match in _DOMAIN_IN_TEXT.finditer(text_without_urls)}
        public_ips = set()
        for match in _IP_IN_TEXT.finditer(text_without_urls):
            address = self.__refang(match[1]) + (match[2] or "")
            is_public, _ = check_if_public_ip(address)
            if is_public:
                public_ips.add(address)

        if len(urls) + len(domains) + len(public_ips) > 1:
            return {
                **REST_IGNORED,
                "alert_user": 1,
                "info": "This sentence contains multiple possible IoCs. Enter the one you want to save.",
            }

        if urls:
            return urls[0]
        if domains:
            return next(iter(domains))

        cleaned_ioc_text = self.__refang(text)
        is_public_ip, cleaned_ioc_text = check_if_public_ip(cleaned_ioc_text, clean=True)
        if is_public_ip is None and public_ips:
            return next(iter(public_ips))
        return cleaned_ioc_text

    def _refang_url(self, match):
        scheme = match["scheme"].lower().replace("xx", "tt")
        body = _DEFANGED_DOT.sub(".", match["body"])
        trailing_punctuation = ".,;!?'" + "".join(self.web_svc.QUOTES)
        opening = match.string[match.start() - 1 : match.start()]
        closing = _URL_PROSE_DELIMITERS.get(opening)
        if closing:
            if match.string[match.end() : match.end() + 1] == closing:
                # Angle brackets and double quotes already stop the URL match.
                return f"{scheme}://{body}"
            if opening in "([{":
                depth = 0
                for index, character in enumerate(body):
                    if character == opening:
                        depth += 1
                    elif character == closing:
                        if depth == 0:
                            return f"{scheme}://{body[:index]}"
                        depth -= 1
            else:
                outside_punctuation = trailing_punctuation + "".join(self.web_svc.PERIODS + self.web_svc.HYPHENS)
                enclosed = body.rstrip(outside_punctuation.replace(closing, ""))
                if enclosed.endswith(closing):
                    return f"{scheme}://{enclosed[:-1]}"

        body = body.rstrip(trailing_punctuation)
        for opening, closing in (("(", ")"), ("[", "]"), ("{", "}")):
            while body.endswith(closing) and body.count(closing) > body.count(opening):
                body = body[:-1].rstrip(trailing_punctuation)
        return f"{scheme}://{body}"

    async def update_ioc(self, request, criteria=None, adding=False, deleting=False):
        """Function to update a sentence as an indicator of compromise."""
        if adding and deleting:
            raise ValueError("Parameters for adding and deleting are both set to True.")
        default_error, success = {"error": "Error updating IoC."}, REST_SUCCESS.copy()
        sentence_data, report_id, error = await self.check_edit_sentence_permission(
            request, criteria, default_error, "update-ioc", strict=True
        )
        if error:
            return error

        table = "report_sentence_indicators_of_compromise"
        db_query = {"report_id": report_id, "sentence_id": sentence_data[UID]}

        if deleting:
            await self.dao.delete(table, db_query)
            success.update({"info": "The selected sentence is no longer flagged as an IoC.", "alert_user": 1})
            return success

        text = criteria.get("ioc_text", "").strip()
        existing = await self.dao.get(table, db_query)
        if (adding and existing) or (not text):  # prevent duplicates
            return default_error
        # Don't automatically clean IoC for the user
        is_public_ip, _cleaned_ip = check_if_public_ip(text, clean=False)

        if is_public_ip is False:  # avoid `if not` because None means not an IP address
            error_msg = (
                "This appears to be a link-local, multicast, or private IP address. "
                "This cannot be flagged as an IoC. (Contact us if this is incorrect!)"
            )
            return {"error": error_msg, "alert_user": 1}

        if existing and not adding:
            if existing[0]["refanged_sentence_text"] == text:
                return REST_IGNORED
            await self.dao.update(table, where=db_query, data={"refanged_sentence_text": text})
            success.update({"info": "This sentence-IoC text has been updated.", "alert_user": 1})
        else:
            await self.dao.insert_generate_uid(table, dict(**db_query, refanged_sentence_text=text))
            success.update({"info": "The selected sentence has been flagged as an IoC.", "alert_user": 1})

        return success

    def __refang(self, ioc_text):
        """Function to remove artifacts from common defangs."""
        if not ioc_text:
            return

        ioc_text = ioc_text.replace("\n", "").replace(" ", "")
        # Make some characters consistent
        replace_periods = "[{}]+".format(re.escape("".join(self.web_svc.PERIODS)))
        ioc_text = re.sub(replace_periods, ".", ioc_text)
        # 2 x single quotes in the regex below adds the single quote to the character set; do a separate remove
        remove_quotes = "[{}]+".format(re.escape("".join(set(self.web_svc.QUOTES) - {"''"})))
        ioc_text = re.sub(remove_quotes, "", ioc_text)
        ioc_text = re.sub("({})+".format(re.escape("''")), "", ioc_text)

        ioc_text = (
            ioc_text.replace(",", ".")
            .replace("[dot]", ".")
            .replace("(dot)", ".")
            .replace("[.]", ".")
            .replace("(.)", ".")
            .replace("[at]", "@")
            .replace("(at)", "@")
            .replace("[@]", "@")
            .replace("(@)", "@")
            .replace("[:]", ":")
            .replace("(:)", ":")
            .replace("(", "")
            .replace(")", "")
            .replace("[", "")
            .replace("]", "")
        )

        # Replacements to make at the beginning and end of the string
        replace_start = ("*",) + self.web_svc.BULLET_POINTS + self.web_svc.HYPHENS
        replace_end = (".",) + self.web_svc.HYPHENS
        replace_start_pattern = "^[{}]+".format(re.escape("".join(replace_start)))
        replace_end_pattern = "[{}]+$".format(re.escape("".join(replace_end)))

        ioc_text = re.sub(replace_start_pattern, "", ioc_text)
        # Special case: not removing but replacing leading 'hxxp'
        if ioc_text.startswith("hxxp"):
            ioc_text = ioc_text.replace("hxxp", "http", 1)
        ioc_text = re.sub(replace_end_pattern, "", ioc_text)

        return ioc_text
