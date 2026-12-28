import json
from contextlib import suppress

from aiohttp_jinja2 import web

from threadcomponents.constants import TITLE, UID, URL
from threadcomponents.enums import ReportStatus
from threadcomponents.reports.afb_exporter import AFBExporter

STATUS = "current_status"
DATE_WRITTEN = "date_written_str"
START_DATE = "start_date_str"
END_DATE = "end_date_str"


def sanitise_filename(filename=""):
    """Function to produce a string which is filename-friendly."""
    # Preserve any quotes by replacing all with ' (which is accepted by Windows OS unlike " which is not)
    temp_fn = filename.replace('"', "'").replace("’", "'").replace("“", "'").replace("”", "'")
    # Join all characters (replacing invalid ones with _) to produce final filename
    return "".join([x if (x.isalnum() or x in "-'") else "_" for x in temp_fn])


class ReportExporter:
    """A class to help with exporting reports."""

    def __init__(self, services):
        self.dao = services["dao"]
        self.data_svc = services["data_svc"]
        self.web_svc = services["web_svc"]
        self.attack_data_svc = services["attack_data_svc"]
        self.is_local = self.web_svc.is_local

    async def check_request_for_export(self, request, action):
        """Checks a request can return report-data for export."""
        # Get the report from the database
        report_title = request.match_info.get(self.web_svc.REPORT_PARAM)
        report = await self.data_svc.get_report_by_title(report_title=report_title, add_expiry_bool=(not self.is_local))
        try:
            # Ensure a valid report title has been passed in the request
            report = report[0]
            report_status = report[STATUS]
            _ = report[UID]
            _ = report[URL]
            _ = report[TITLE]
            _ = report[DATE_WRITTEN]
            _ = report[START_DATE]
            _ = report[END_DATE]
        except (KeyError, IndexError):
            raise web.HTTPNotFound()
        # Found a valid report, check if protected by token
        await self.web_svc.action_allowed(request, action, context={"report": report})
        # A queued report would pass the above checks but be blank; raise an error instead
        if report_status not in [
            ReportStatus.NEEDS_REVIEW.value,
            ReportStatus.IN_REVIEW.value,
            ReportStatus.COMPLETED.value,
        ]:
            raise web.HTTPNotFound()
        return report

    async def afb_export(self, request):
        """Exports a report in an AFB format."""
        report = await self.check_request_for_export(request, "afb-export")
        report_id = report[UID]
        report_title = report[TITLE]
        techniques = await self.data_svc.get_confirmed_techniques_for_afb_export(report_id)

        data = AFBExporter(report_title, techniques).export()
        filename = f"{sanitise_filename(report_title)}.afb"
        return filename, json.dumps(data, indent=4)

    async def nav_export(self, request):
        """Exports a report in a navigator-friendly format."""
        report = await self.check_request_for_export(request, "nav-export")
        report_id = report[UID]
        report_title = report[TITLE]
        date_of = report[DATE_WRITTEN]
        start_date = report[START_DATE]
        end_date = report[END_DATE]

        # Get the report categories and keywords
        categories = await self.data_svc.get_report_categories_for_display(report_id)
        keywords = await self.data_svc.get_report_aggressors_victims(report_id)
        # We aren't saving victim-groups as of now
        keywords["victims"].pop("groups")
        keywords["victims"]["categories"] = categories
        # Create the layer name and description
        attack_version = self.attack_data_svc.attack_version
        enterprise_layer_description = f"Enterprise techniques used by '{report_title}'"
        version_number = None
        if attack_version:
            enterprise_layer_description += f", ATT&CK v{attack_version}"
            with suppress(ValueError):
                version_number = float(attack_version)

        # Enterprise navigator layer
        enterprise_layer = {
            "name": report_title,
            "domain": "mitre-enterprise",
            "description": enterprise_layer_description,
            # A number, as this has always been; null if we do not know which release our data is from
            "version": version_number,
            "aggressors": {},
            "victims": {},
            "article_date_published": date_of,
            "report_start_date": start_date,
            "report_end_date": end_date,
            "techniques": [],
            # white for non-used, blue for used
            "gradient": {"colors": ["#ffffff", "#66b1ff"], "minValue": 0, "maxValue": 1},
            "legendItems": [{"label": f"used by {report_title}", "color": "#66b1ff"}],
        }
        enterprise_layer.update(keywords)

        # Get confirmed techniques for the report from the database
        techniques = await self.data_svc.get_confirmed_techniques_for_nav_export(report_id)

        # Append techniques to enterprise layer
        for technique in techniques:
            enterprise_layer["techniques"].append(technique)

        # Return as a filename, JSON string tuple
        filename = f"{sanitise_filename(report_title)}.json"
        return filename, json.dumps(enterprise_layer, indent=4)

    async def pdf_export(self, request):
        report = await self.check_request_for_export(request, "pdf-export")
        report_id = report[UID]
        title = report[TITLE]
        report_url = report[URL]
        report_status = report[STATUS]
        date_of = report[DATE_WRITTEN] or "-"
        start_date = report[START_DATE] or "-"
        end_date = report[END_DATE] or "-"

        # Continue with the method and retrieve the report's sentences and aggressors/victims
        flatten_sentences = self.is_local or not self.dao.db.IS_POSTGRESQL
        report_data = await self.data_svc.export_report_data(
            report=report, report_id=report_id, flatten_sentences=flatten_sentences
        )
        sentences = report_data.get("sentences", [])
        keywords = {"aggressors": report_data["aggressors"], "victims": report_data["victims"]}
        indicators_of_compromise = report_data.get("indicators_of_compromise", [])
        all_regions = {
            r for sub_r in [keywords[k].get("region_ids", []) for k in ["aggressors", "victims"]] for r in sub_r
        }

        dd = self.pdfmake_create_initial_dd()
        self.pdfmake_add_base_report_data(dd, title, report_status, report_url, date_of, start_date, end_date)
        self.pdfmake_add_keywords_table(dd, keywords, all_regions)
        self.pdfmake_add_sentences_attack_ioc_tables(dd, sentences, indicators_of_compromise, flatten_sentences)
        self.pdfmake_add_supporting_country_info(dd, all_regions)
        return dd

    @staticmethod
    def pdfmake_create_initial_dd():
        """Initialises and returns a dictionary to use with pdfmake."""
        dd = {}
        # Default background which will be replaced by logo via client-side
        dd["background"] = "Report by Vrax"
        dd["content"] = []
        # The styles for this pdf - hyperlink styling needed to be added manually
        dd["styles"] = {
            "header": {"fontSize": 25, "bold": True, "alignment": "center"},
            "bold": {"bold": True},
            "sub_header": {"fontSize": 15, "bold": True},
            "url": {"color": "blue", "decoration": "underline"},
        }
        return dd

    @staticmethod
    def pdfmake_add_base_report_data(dd, title, status, url, date_of, start_date, end_date):
        """Adds report data to existing pdfmake-dictionary-data, dd."""
        # Document MetaData Info
        # See https://pdfmake.github.io/docs/document-definition-object/document-medatadata/
        dd["info"] = {}
        dd["info"]["title"] = sanitise_filename(title)
        dd["info"]["creator"] = url

        # Add the text to the document
        dd["content"].append({"text": title, "style": "header"})  # begin with title of document
        dd["content"].append({"text": "\n"})  # Blank line after title
        # Extra content if this report hasn't been completed: highlight it's a draft
        if status != ReportStatus.COMPLETED.value:
            dd["content"].append(
                {
                    "text": "DRAFT: Please note this report is still being analysed. "
                    "Techniques listed here may change later on.",
                    "style": "sub_header",
                }
            )
            dd["content"].append({"text": "\n"})  # Blank line before report's URL
            dd["watermark"] = {"text": "DRAFT", "opacity": 0.3, "bold": True, "angle": 70}

        dd["content"].append({"text": "Original work at the below link\n\n", "style": "sub_header"})
        dd["content"].append({"text": "URL:", "style": "bold"})  # State report's source
        dd["content"].append({"text": url, "style": "url"})
        dd["content"].append({"text": "\n"})  # Blank line after URL
        dd["content"].append({"text": f"Article Publication Date: {date_of}", "style": "bold"})
        dd["content"].append({"text": "\n"})  # Blank line after report date
        dd["content"].append({"text": f"Techniques Start Date: {start_date}", "style": "bold"})
        dd["content"].append({"text": "\n"})
        dd["content"].append({"text": f"Techniques End Date: {end_date}", "style": "bold"})
        dd["content"].append({"text": "\n"})  # Blank line after technique dates

    @staticmethod
    def pdfmake_add_keywords_table(dd, keywords, all_regions):
        """Adds report-keywords to existing pdfmake-dictionary-data, dd."""
        # Table for keywords
        k_table = {"headerRows": 1, "widths": ["28%", "36%", "36%"], "body": []}
        k_table["body"].append(["", {"text": "Aggressors", "style": "bold"}, {"text": "Victims", "style": "bold"}])
        k_table_cols = ["aggressors", "victims"]

        # For each row, build up the column values based on the keywords dictionary
        regions_col_name = "Regions & Political Blocs" + ("*" if all_regions else "")
        rows = [
            ("Groups", "groups", None),
            ("Categories", "categories", "categories_all"),
            (regions_col_name, "regions", "regions_all"),
            ("Countries", "countries", "countries_all"),
        ]

        for r_name, r_key, rk_all in rows:
            row = [{"text": r_name, "style": "bold"}]

            for col in k_table_cols:
                k_vals, k_is_all = keywords[col].get(r_key, []), keywords[col].get(rk_all)
                # We're either flagging 'All' values, listing the values or listing no values ('-')
                if k_is_all:
                    row.append({"text": "All", "style": "bold"})
                elif k_vals:
                    row.append({"ul": k_vals})
                else:
                    row.append("-")

            k_table["body"].append(row)

        dd["content"].append({"table": k_table})
        dd["content"].append({"text": "\n"})  # Blank line after keywords

    def pdfmake_add_sentences_attack_ioc_tables(self, dd, sentences, iocs, flatten_sentences=True):
        """Adds report-sentences to existing pdfmake-dictionary-data, dd."""
        # Table for found attacks
        header_row = []
        for column_header in ["ID", "Name", "Identified Sentence", "Start Date", "End Date"]:
            header_row.append({"text": column_header, "style": "bold"})
        table = {"headerRows": 1, "widths": ["10%", "16%", "50%", "12%", "12%"], "body": [header_row]}

        # Table for indicators of compromise
        ioc_header_row = []
        for column_header in ["Indicators of Compromise"]:
            ioc_header_row.append({"text": column_header, "style": "bold"})
        ioc_table = {"headerRows": 1, "widths": ["100%"], "body": [ioc_header_row]}

        if flatten_sentences:
            sen_rows, ioc_rows = self._pdfmake_add_flattened_sentences(dd, sentences, iocs)
        else:
            sen_rows, ioc_rows = self._pdfmake_add_sentences_grouped_by_attacks(dd, sentences, iocs)

        # Append tables to the end
        table["body"] += sen_rows if sen_rows else []
        dd["content"].append({"table": table})
        dd["content"].append({"text": "\n"})
        ioc_table["body"] += ioc_rows if ioc_rows else [["-"]]
        dd["content"].append({"table": ioc_table})

    def _pdfmake_add_flattened_sentences(self, dd, sentences, indicators_of_compromise):
        """Adds a list of report-sentences to existing dictionary, dd, and returns table rows for sentences and IoCs."""
        sen_table_rows = []
        ioc_table_rows = []

        seen_sentences = set()  # set to prevent duplicate sentences being exported
        for sentence in sentences:
            sen_id, sen_text = sentence["uid"], sentence["text"]

            # Add the article text to the PDF for local-use only
            if self.is_local and (sen_id not in seen_sentences):
                dd["content"].append(sen_text)
                seen_sentences.add(sen_id)

            if sentence["attack_tid"] and sentence["active_hit"] and not sentence["inactive_attack"]:
                # Append any attack for this sentence to the table; prefix parent-tech for any sub-technique
                tech_name, parent_tech = sentence["attack_technique_name"], sentence.get("attack_parent_name")
                tech_name = f"{parent_tech}: {tech_name}" if parent_tech else tech_name
                sen_table_rows.append(
                    [
                        sentence["attack_tid"],
                        tech_name,
                        sen_text,
                        sentence.get("tech_start_date"),
                        sentence.get("tech_end_date"),
                    ]
                )

            # Check if IoC
            if any(ioc["sentence_id"] == sen_id for ioc in indicators_of_compromise):
                ioc_table_rows.append([sen_text])

        return sen_table_rows, ioc_table_rows

    def _pdfmake_add_sentences_grouped_by_attacks(self, dd, sentences, indicators_of_compromise):
        """Adds grouped-by attack-data to existing dictionary, dd, and returns table rows for sentences and IoCs."""
        sen_table_rows = []
        ioc_table_rows = []

        seen_sentences = set()  # set to prevent duplicate sentences being exported
        for attack in sentences:
            # Prefix parent-tech for any sub-technique
            tech_name, parent_tech = attack["attack_technique_name"], attack.get("attack_parent_name")
            tech_name = f"{parent_tech}: {tech_name}" if parent_tech else tech_name
            mappings = attack["mappings"] or []
            mappings_added = 0
            tid_cell = {"text": attack["attack_tid"]}
            attack_name_cell = {"text": tech_name}

            for mapping in mappings:
                sen_id, sen_text = mapping["uid"], mapping["text"]

                # Add the article text to the PDF for local-use only
                if self.is_local and (sen_id not in seen_sentences):
                    dd["content"].append(sen_text)
                    seen_sentences.add(sen_id)

                if attack["attack_tid"] and mapping["active_hit"] and not attack["inactive_attack"]:
                    # If mappings have already been added, this determines if we need to add attack-info
                    row = [sen_text, mapping.get("tech_start_date"), mapping.get("tech_end_date")]
                    if mappings_added:
                        row.insert(0, "")
                        row.insert(0, "")
                    else:
                        row.insert(0, attack_name_cell)
                        row.insert(0, tid_cell)

                    sen_table_rows.append(row)
                    mappings_added += 1

                # Check if IoC
                if any(ioc["sentence_id"] == sen_id for ioc in indicators_of_compromise):
                    ioc_table_rows.append([sen_text])

            # Have the attack-data cover multiple table-rows for as many mappings there are
            if mappings_added > 1:
                tid_cell.update(rowSpan=mappings_added)
                attack_name_cell.update(rowSpan=mappings_added)

        return sen_table_rows, ioc_table_rows

    def pdfmake_add_supporting_country_info(self, dd, all_regions):
        """Adds regions/countries info to existing pdfmake-dictionary-data, dd."""
        note = (
            "Any countries listed in this report - from predefined lists by Vrax; excluding those "
            "quoted from the article text - have been taken from open-source lists."
        )
        dd["content"].append({"text": "\n" + note})

        # Expansion on regions if applicable
        if all_regions:
            dd["content"].append({"text": "\n*Vrax defines these regions as follows:\n\n", "pageBreak": "before"})
            regions_table = {"widths": ["35%", "65%"], "body": []}

            for region_id in all_regions:
                country_codes = self.data_svc.region_countries_dict.get(region_id, [])
                country_list = [self.data_svc.country_dict.get(c, "") for c in country_codes]
                country_list.sort()
                r_row = [{"text": self.data_svc.region_dict.get(region_id)}, {"ul": country_list}]
                regions_table["body"].append(r_row)

            dd["content"].append({"table": regions_table})
