/**
 * Client-side checks for the contract form, mirroring contracts/service.py::_validate so a
 * bad value is caught before the round trip. The server repeats every check (and bulk
 * import goes only through the server).
 */
export const MAX_CONTRACT_VALUE = 1_000_000_000_000; // keep in step with service.MAX_VALUE
const MAX_HOURS = 100000;
const MAX_NOTICE_DAYS = 3650;

type ContractFields = {
  reference: string; title: string; kind: string; parent_id: string; supplier_name: string;
  customer_id: string; department_id: string;
  start_date: string; end_date: string; po_date: string;
  value: string; notice_days: string; hours_total: string;
};

/** The first problem with the form, as a sentence for the user, or null when it can be saved. */
export function contractFormError(f: ContractFields): string | null {
  if (!f.reference.trim()) return "Enter the contract number.";
  if (!f.title.trim()) return "Enter a title.";
  if (f.kind === "supplier" && !f.parent_id && !f.supplier_name.trim()) return "Enter the supplier.";
  if (f.kind === "customer" && !f.parent_id && !f.customer_id) return "Choose the customer this contract covers.";
  if (f.kind === "internal" && !f.parent_id && !f.department_id) return "Choose the department this contract covers.";
  if (f.start_date && f.end_date && f.end_date <= f.start_date) return "The end date must be after the start date.";
  if (f.value !== "") {
    const v = Number(f.value);
    if (!Number.isFinite(v)) return "Value must be a number.";
    if (v < 0) return "Value can't be negative.";
    if (v > MAX_CONTRACT_VALUE) return "Value is too large (the most is 1,000,000,000,000).";
  }
  if (f.notice_days !== "") {
    const n = Number(f.notice_days);
    if (!Number.isInteger(n) || n < 0 || n > MAX_NOTICE_DAYS) return "Renewal alert must be a whole number of days from 0 to 3650.";
  }
  if (f.kind !== "supplier" && f.hours_total !== "") {
    const h = Number(f.hours_total);
    if (!Number.isFinite(h) || h <= 0 || h > MAX_HOURS) return "Pre-paid hours must be more than 0 and at most 100,000.";
  }
  return null;
}
