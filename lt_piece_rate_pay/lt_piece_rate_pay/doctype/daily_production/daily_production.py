import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import ceil


class DailyProduction(Document):

    def before_insert(self):
        # Force new amendments to always start in 'Draft' state
        if self.amended_from or self.is_new():
            self.workflow_state = "Draft"

    def on_update(self):
        # Triggers on every save/update
        self.handle_parent_rejection_on_approval()

    # =========================================================
    # REJECT PARENT DOCUMENT ONLY WHEN NEW DOC IS APPROVED
    # =========================================================
    def handle_parent_rejection_on_approval(self):
        """
        While this doc is 'Draft', nothing happens to parent doc.
        When this doc becomes 'Approved', parent doc becomes 'Rejected'.
        """
        if self.workflow_state == "Approved" and self.amended_from:
            parent_state = frappe.db.get_value("Daily Production", self.amended_from, "workflow_state")
            
            # Change parent document state to 'Rejected'
            if parent_state != "Rejected":
                frappe.db.set_value("Daily Production", self.amended_from, "workflow_state", "Rejected")
                frappe.msgprint(
                    _("Previous document <b>{0}</b> has been marked as <b>Rejected</b>.").format(self.amended_from),
                    alert=True
                )


    # =========================================================
    # MAIN VALIDATE
    # =========================================================
    def validate(self):
        self.validate_duplicate_in_parent()

        if not self.need_update:
            self.sync_latest_done_quantity()

        if self.is_revised !=1:
            self.validate_color_quantities()
        self.set_totals_from_colors()
        if self.is_new() and self.need_update:
            self.sync_latest_done_quantity()
        self.validate_process_quantities()
        self.validate_zero_quantity_details()
        if self.is_subcontracted!=1:
            self.total_rows_amount()
        self.validate_process_hierarchy()

    def validate_duplicate_in_parent(self):
        seen_pairs = {}

        for row in self.get("daily_production_colors", []):
            style = (row.style or "").strip()
            color = (row.color or "").strip()

            if not style or not color:
                continue

            pair = (style.lower(), color.lower())

            if pair in seen_pairs:
                first_row_idx = seen_pairs[pair]
                frappe.throw(_(
                    "❌ <b>Duplicate Entry (Row #{0} &amp; Row #{1})</b><br><br>"
                    "<b>Style:</b> {2} | <b>Color:</b> {3}<br><br>"
                    "Row #{1} duplicates Row #{0} in <b>Daily Production Colors</b>."
                ).format(first_row_idx, row.idx, row.style, row.color))

            seen_pairs[pair] = row.idx

    # =========================================================
    # TOTAL CALCULATION
    # =========================================================
    def set_totals_from_colors(self):

        total_qty = 0
        completed_qty = 0
        bill_qty = 0

        for row in self.daily_production_colors:
            total_qty += (row.color_quantity or 0)
            completed_qty += (row.done_quantity or 0)
            bill_qty += (row.ongoing_quantity or 0)

        self.total_quantity = total_qty
        self.completed_quantity = completed_qty
        self.bill_quantity = bill_qty

    # =========================================================
    # COLOR VALIDATION (row-level only)
    # =========================================================
    def validate_color_quantities(self):

        for row in self.daily_production_colors:

            allowed_qty = row.color_quantity or 0
            done = row.done_quantity or 0
            ongoing = row.ongoing_quantity or 0
            current_entry = done + ongoing

            if current_entry > allowed_qty:

                remaining = allowed_qty - (done or 0)

                frappe.throw(
                    _(
                        "❌ Quantity Exceeded for Style <b>{0}</b>, Color <b>{1}</b><br><br>"
                        "Allowed Quantity: <b>{2}</b><br>"
                        "Already Used (Max DB): <b>{3}</b><br>"
                        "Your Entry (Done + Ongoing): <b>{4}</b><br>"
                        "Remaining Allowed: <b>{5}</b><br><br>"
                        "Please adjust your entry before saving."
                    ).format(
                        row.style,
                        row.color,
                        allowed_qty,
                        done,
                        current_entry,
                        remaining
                    ),
                    title=_("Quantity Exceeded")
                )

    # =========================================================
    # PROCESS VALIDATION
    # =========================================================
    def validate_process_quantities(self):

        bill_qty = self.bill_quantity or 0
        process_map = {}

        for d in self.daily_production_details:
            if self.has_sub_process==1:
                if d.process_name:
                    process_map[d.process_name] = process_map.get(d.process_name, 0) + (d.quantity or 0)
            else:
                key = self.process_type or "Main Process"
                process_map[key] = process_map.get(key, 0) + (d.quantity or 0)
        for process, qty in process_map.items():
            if qty > bill_qty:
                frappe.throw(
                    f"Process <b>{process}</b> exceeds Bill Quantity"
                )

    # =========================================================
    # AMOUNT CALCULATION
    # =========================================================
    def total_rows_amount(self):

        salary=0 
        contract=0
        total = 0

        for row in self.daily_production_details:
            row.amount = ceil(((row.quantity or 0) * (row.rate or 0)) / 12.0)
            if row.employee_type== "Contract":
                contract +=row.amount or 0
            elif row.employee_type== "Salary":
                salary +=row.amount or 0
            total += row.amount or 0

        self.contract_amount=contract
        self.salary_amount=salary
        self.total_amount = total
    
    def sync_latest_done_quantity(self):
        doc_before_save = self.get_doc_before_save()
        # -----------------------------------------------------
        # 1. APPROVAL TRANSITION (Draft -> Approved):
        #    Do NOT recalculate. Just freeze what was in Draft.
        # -----------------------------------------------------
        if doc_before_save and doc_before_save.workflow_state == "Draft" and self.workflow_state == "Approved":
            prev_colors = {(d.style, d.color): d.done_quantity for d in doc_before_save.daily_production_colors}

            for row in self.daily_production_colors:
                key = (row.style, row.color)
                if key in prev_colors and prev_colors[key] is not None:
                    row.done_quantity = prev_colors[key]
            return

        # -----------------------------------------------------
        # 2. AMENDMENT (First Save):
        #    Copy exact done_quantity from the parent document
        # -----------------------------------------------------
        if self.amended_from and (self.is_new() or self.workflow_state == "Draft"):

            parent_colors = frappe.db.get_all(
                "Daily Production Colors",
                filters={"parent": self.amended_from},
                fields=["style", "color", "done_quantity"]
            )
            parent_map = {(d.style, d.color): d.done_quantity for d in parent_colors}

            for row in self.daily_production_colors:
                key = (row.style, row.color)
                if key in parent_map:
                    row.done_quantity = parent_map[key] or 0
            return

        # Extract base document name (e.g. 'DP-2026-0035' from 'DP-2026-0035-6')
        root_name = self.name.split('-')[0] + '-' + self.name.split('-')[1] + '-' + self.name.split('-')[2] if self.name and len(self.name.split('-')) >= 3 else self.name

        for row in self.daily_production_colors:

            latest = frappe.db.sql("""
                SELECT
                    COALESCE(
                        MAX(
                            IFNULL(dpc.done_quantity, 0)
                            + IFNULL(dpc.ongoing_quantity, 0)
                        ),
                        0
                    )

                FROM `tabDaily Production Colors` dpc
                INNER JOIN `tabDaily Production` dp
                    ON dp.name = dpc.parent

                WHERE
                    dp.po = %s
                    AND dp.process_type = %s
                    AND dpc.style = %s
                    AND dpc.color = %s
                    AND dp.workflow_state IN ('Approved', 'Draft')
                    AND dp.is_revised != 1
                    AND dp.name != %s
                    AND (%s IS NULL OR dp.name NOT LIKE %s)
            """, (
                self.po,
                self.process_type,
                row.style,
                row.color,
                self.name,
                root_name,
                f"{root_name}%"
            ))[0][0] or 0

            current = row.done_quantity or 0

            # =====================================================
            # 🔥 YOUR CONDITION (IMPORTANT CHANGE)
            # =====================================================
            if latest > current:
                row.done_quantity = latest


    
    def validate_zero_quantity_details(self):
        """Ensures no row in Daily Production Details has 0 or empty quantity."""
        invalid_rows = []

        for idx, row in enumerate(self.daily_production_details, start=1):
            if (row.quantity or 0) <= 0:
                process = row.process_name or _("Not Selected")
                employee = row.employee or _("Not Selected")
                invalid_rows.append((idx, process, employee))

        if invalid_rows:
            formatted_list = "<br>".join([
                _("• <b>Row #{0}:</b> Process: <b>{1}</b> | Employee: <b>{2}</b>").format(row_num, proc, emp)
                for row_num, proc, emp in invalid_rows
            ])

            frappe.throw(
                _(
                    "❌ <b>Zero Quantity Detected</b><br><br>"
                    "The following rows in <b>Daily Production Details</b> have a quantity of 0:<br><br>"
                    "{0}<br><br>"
                    "Please enter a valid quantity greater than 0 before saving."
                ).format(formatted_list),
                title=_("Invalid Quantity")
            )
    
    
    def validate_process_hierarchy(self):
        # 1. Skip if document is revised
        if self.is_revised == 1:
            return

        proc_key = (self.process_type or "").strip().lower()
        
        # 2. Hierarchy only enforces limits on Sewing and Iron
        if proc_key not in ["sewing", "iron"]:
            return

        # Iterate through child table rows
        for row in self.get("daily_production_colors", []):
            # 3. Skip row-wise if checkbox is checked
            if row.skip_hierarchy == 1:
                continue
            
            if not row.style or not row.color:
                continue

            # Calculate current document's total quantity (Done + Ongoing)
            current_qty = float(row.done_quantity or 0) + float(row.ongoing_quantity or 0)

            # Query cumulative totals from existing (other) documents using MAX
            results = frappe.db.sql("""
                SELECT
                    LOWER(TRIM(dp.process_type)) as process_key,
                    COALESCE(MAX(IFNULL(dpc.done_quantity, 0) + IFNULL(dpc.ongoing_quantity, 0)), 0) as total_qty
                FROM `tabDaily Production Colors` dpc
                INNER JOIN `tabDaily Production` dp ON dp.name = dpc.parent
                WHERE
                    dp.po = %s
                    AND dpc.style = %s
                    AND dpc.color = %s
                    AND dp.workflow_state IN ('Approved', 'Draft')
                    AND dp.is_revised != 1
                    AND IFNULL(dpc.skip_hierarchy, 0) != 1
                    AND dp.name != %s
                GROUP BY LOWER(TRIM(dp.process_type))
            """, (self.po, row.style, row.color, self.name or ""), as_dict=True)

            totals = {r.process_key: float(r.total_qty) for r in results if r.get("process_key")}
            
            # Use max() instead of addition (+) to compare past documents against the current document
            totals[proc_key] = max(totals.get(proc_key, 0.0), current_qty)

            cutting = totals.get("cutting", 0.0)
            sewing = totals.get("sewing", 0.0)
            iron = totals.get("iron", 0.0)

            # ---------------------------------------------------------
            # VALIDATION 1: Sewing > Cutting
            # ---------------------------------------------------------
            if proc_key == "sewing" and sewing > cutting:
                frappe.throw(_(
                    "❌ <b>Process Hierarchy Violation (Row #{0})</b><br><br>"
                    "<b>Style:</b> {1} | <b>Color:</b> {2}<br><br>"
                    "• <b>Cutting Total:</b> {3}<br>"
                    "• <b>Sewing Total (Attempted):</b> {4}<br><br>"
                    "<b>Sewing</b> quantity cannot exceed <b>Cutting</b> quantity."
                ).format(row.idx, row.style, row.color, cutting, sewing))

            # ---------------------------------------------------------
            # VALIDATION 2: Iron > Sewing OR Iron > Cutting
            # ---------------------------------------------------------
            if proc_key == "iron" and (iron > sewing or iron > cutting):
                exceeded_target = "Sewing" if iron > sewing else "Cutting"
                target_qty = sewing if iron > sewing else cutting

                frappe.throw(_(
                    "❌ <b>Process Hierarchy Violation (Row #{0})</b><br><br>"
                    "<b>Style:</b> {1} | <b>Color:</b> {2}<br><br>"
                    "• <b>Cutting Total:</b> {3}<br>"
                    "• <b>Sewing Total:</b> {4}<br>"
                    "• <b>Iron Total (Attempted):</b> {5}<br><br>"
                    "<b>Iron</b> quantity cannot exceed <b>{6}</b> quantity ({7} total)."
                ).format(row.idx, row.style, row.color, cutting, sewing, iron, exceeded_target, target_qty))

# =========================================================
# ⭐ API: GET MAX (done + ongoing)
# =========================================================
@frappe.whitelist()
def get_done_quantity(po, style, color, process_type, current_doc=None):

    if not (po and style and color and process_type):
        return 0

    max_value = frappe.db.sql("""
        SELECT
            COALESCE(
                MAX(
                    IFNULL(dpc.done_quantity, 0)
                    + IFNULL(dpc.ongoing_quantity, 0)
                ),
                0
            )

        FROM `tabDaily Production Colors` dpc
        INNER JOIN `tabDaily Production` dp
            ON dp.name = dpc.parent

        WHERE
            dp.po = %s
            AND dp.process_type = %s
            AND dpc.style = %s
            AND dpc.color = %s
            AND dp.is_revised != 1
            AND dp.workflow_state IN ('Approved', 'Draft')
            AND (%s IS NULL OR dp.name != %s)

    """, (po, process_type, style, color, current_doc, current_doc))[0][0] or 0

    return max_value


# @frappe.whitelist()
# def check_process_hierarchy(po, style, color, process_type, current_qty=0, current_doc=None):
#     """API endpoint to validate hierarchy on client side and display message with frappe.msgprint."""
#     current_qty = float(current_qty or 0)

#     # Normalize input process_type to lowercase (e.g. 'CUTTING' or 'Cutting' -> 'cutting')
#     proc_key = str(process_type or "").strip().lower()
    
#     # Query cumulative totals from existing documents with lowercased process_key alias
#     results = frappe.db.sql("""
#         SELECT
#             LOWER(TRIM(dp.process_type)) as process_key,
#             COALESCE(MAX(IFNULL(dpc.done_quantity, 0) + IFNULL(dpc.ongoing_quantity, 0)), 0) as total_qty
#         FROM `tabDaily Production Colors` dpc
#         INNER JOIN `tabDaily Production` dp ON dp.name = dpc.parent
#         WHERE
#             dp.po = %s
#             AND dpc.style = %s
#             AND dpc.color = %s
#             AND dp.workflow_state IN ('Approved', 'Draft')
#             AND dp.is_revised != 1
#             AND IFNULL(dpc.skip_hierarchy, 0) != 1
#             AND (%s IS NULL OR dp.name != %s)
#         GROUP BY LOWER(TRIM(dp.process_type))
#     """, (po, style, color, current_doc or "", current_doc or ""), as_dict=True)

#     totals = {r.process_key: float(r.total_qty) for r in results if r.get("process_key")}
    
#     # Add proposed quantity to the current process
#     totals[proc_key] = totals.get(proc_key, 0.0) + current_qty

#     # Look up values using lowercase keys
#     cutting = totals.get("cutting", 0.0)
#     sewing = totals.get("sewing", 0.0)
#     iron = totals.get("iron", 0.0)

#     # ---------------------------------------------------------
#     # VALIDATION 1: Sewing > Cutting
#     # ---------------------------------------------------------
#     if proc_key == "sewing" and sewing > cutting:
#         msg = _(
#             "❌ <b>Process Hierarchy Violation</b><br><br>"
#             "<b>Style:</b> {0} | <b>Color:</b> {1}<br><br>"
#             "• <b>Cutting Total:</b> {2}<br>"
#             "• <b>Sewing Total (Attempted):</b> {3}<br>"
#             "• <b>Iron Total:</b> {4}<br><br>"
#             "<b>Sewing</b> quantity cannot exceed <b>Cutting</b> quantity."
#         ).format(style, color, cutting, sewing, iron)

#         return {
#             "valid": False,
#             "message": msg,
#             "cutting": cutting,
#             "sewing": sewing,
#             "iron": iron
#         }

#     # ---------------------------------------------------------
#     # VALIDATION 2: Iron > Sewing OR Iron > Cutting
#     # ---------------------------------------------------------
#     if proc_key == "iron" and (iron > sewing or iron > cutting):
#         exceeded_target = "Sewing" if iron > sewing else "Cutting"
#         target_qty = sewing if iron > sewing else cutting

#         msg = _(
#             "❌ <b>Process Hierarchy Violation</b><br><br>"
#             "<b>Style:</b> {0} | <b>Color:</b> {1}<br><br>"
#             "• <b>Cutting Total:</b> {2}<br>"
#             "• <b>Sewing Total:</b> {3}<br>"
#             "• <b>Iron Total (Attempted):</b> {4}<br><br>"
#             "<b>Iron</b> quantity cannot exceed <b>{5}</b> quantity ({6})."
#         ).format(style, color, cutting, sewing, iron, exceeded_target, target_qty)

#         return {
#             "valid": False,
#             "message": msg,
#             "cutting": cutting,
#             "sewing": sewing,
#             "iron": iron
#         }

#     return {"valid": True, "cutting": cutting, "sewing": sewing, "iron": iron}