using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Text;

namespace USZ_ARTEMIS.Core.Timing
{
    /// <summary>The planning timestamps of one plan, read from ESAPI.</summary>
    public sealed class PlanTimes
    {
        public string PlanId { get; set; }
        public string PlanUid { get; set; }
        public string PlanningImageId { get; set; }
        public DateTime? PlanningImageCreated { get; set; }
        public DateTime? StructureSetModified { get; set; }
        public DateTime? PlanCreated { get; set; }
        public DateTime? PlanningApproved { get; set; }
        public DateTime? TreatmentApproved { get; set; }
    }

    /// <summary>One delivered radiation from the ARIA treatment records (RadiationHstry).</summary>
    public sealed class DeliveryRecord
    {
        public long TreatmentRecordSer { get; set; }
        public string PlanUid { get; set; }
        public int? FractionNumber { get; set; }
        public string DeliveryType { get; set; }
        public DateTime? Start { get; set; }
        public DateTime? End { get; set; }
    }

    public sealed class CbctImage
    {
        public string Id { get; set; }
        public DateTime? Created { get; set; }
    }

    /// <summary>One table row: a delivered fraction of a plan, or a plan without recorded deliveries.</summary>
    public sealed class RecordTimesRow
    {
        internal RecordTimesRow(PlanTimes plan, int? fraction, IReadOnlyList<CbctImage> cbcts,
            DateTime? treatmentStart, DateTime? treatmentEnd)
        {
            Plan = plan;
            Fraction = fraction;
            Cbcts = cbcts;
            TreatmentStart = treatmentStart;
            TreatmentEnd = treatmentEnd;
        }

        public PlanTimes Plan { get; }
        public int? Fraction { get; }
        public IReadOnlyList<CbctImage> Cbcts { get; }
        public DateTime? TreatmentStart { get; }
        public DateTime? TreatmentEnd { get; }
    }

    public sealed class RecordTimesTable
    {
        internal RecordTimesTable(IReadOnlyList<RecordTimesRow> rows, IReadOnlyList<CbctImage> unassignedCbcts,
            bool deliveriesAvailable)
        {
            Rows = rows;
            UnassignedCbcts = unassignedCbcts;
            DeliveriesAvailable = deliveriesAvailable;
        }

        public IReadOnlyList<RecordTimesRow> Rows { get; }

        /// <summary>CBCTs with no recorded treatment at or after them, or without a creation time.</summary>
        public IReadOnlyList<CbctImage> UnassignedCbcts { get; }

        /// <summary>False when the treatment records could not be read; treatment and CBCT cells are then n/a.</summary>
        public bool DeliveriesAvailable { get; }
    }

    /// <summary>
    /// Builds the Record times table. Treatment start and end are the earliest start and latest end of the
    /// treatment deliveries of a fraction, so an interrupted and resumed fraction stays one row. A CBCT belongs
    /// to the fraction of the patient's first treatment delivery that starts at or after the CBCT's creation
    /// time, across all of the patient's plans, as in the CBCT recalculation tools.
    /// </summary>
    public static class RecordTimes
    {
        public const string NotAvailable = "n/a";
        public const string TimestampFormat = "yyyy-MM-dd HH:mm:ss";
        public const string CbctIdPrefix = "kVCBCT";

        public static readonly IReadOnlyList<string> Headers = new[]
        {
            "Plan",
            "Planning image",
            "Planning image created",
            "Structure set modified",
            "Plan created",
            "Plan approved",
            "Treatment approved",
            "Fraction",
            "CBCT",
            "Treatment start",
            "Treatment end"
        };

        // DICOM (300A,00CE) delivery types that never deliver treatment dose.
        private static readonly HashSet<string> NonTreatmentDeliveryTypes =
            new HashSet<string>(StringComparer.OrdinalIgnoreCase) { "SETUP", "VERIFICATION", "OPEN_PORTFILM" };

        public static bool IsCbct(string imageId, string imageType)
        {
            if (imageId != null && imageId.StartsWith(CbctIdPrefix, StringComparison.OrdinalIgnoreCase))
                return true;

            string type = imageType ?? "";
            return type.IndexOf("CBCT", StringComparison.OrdinalIgnoreCase) >= 0 ||
                type.IndexOf("CONE BEAM", StringComparison.OrdinalIgnoreCase) >= 0 ||
                type.IndexOf("CONE_BEAM", StringComparison.OrdinalIgnoreCase) >= 0;
        }

        /// <summary>True unless the DICOM delivery type marks a setup, verification or open-field portal image.</summary>
        public static bool IsTreatmentDelivery(string deliveryType)
        {
            return string.IsNullOrWhiteSpace(deliveryType) || !NonTreatmentDeliveryTypes.Contains(deliveryType.Trim());
        }

        /// <param name="plans">The plans to list, in display order.</param>
        /// <param name="deliveries">All delivered radiations of the patient, or null when they could not be read.</param>
        /// <param name="cbcts">All CBCT images of the patient.</param>
        public static RecordTimesTable Build(IEnumerable<PlanTimes> plans, IEnumerable<DeliveryRecord> deliveries,
            IEnumerable<CbctImage> cbcts)
        {
            if (plans == null) throw new ArgumentNullException(nameof(plans));
            var cbctList = (cbcts ?? Enumerable.Empty<CbctImage>()).Where(cbct => cbct != null).ToList();

            if (deliveries == null)
            {
                var planRows = plans.Select(plan => new RecordTimesRow(plan, null, new CbctImage[0], null, null)).ToList();
                return new RecordTimesTable(planRows, SortCbcts(cbctList), false);
            }

            var treatments = deliveries
                .Where(delivery => delivery != null && delivery.Start.HasValue && IsTreatmentDelivery(delivery.DeliveryType))
                .OrderBy(delivery => delivery.Start.Value)
                .ThenBy(delivery => delivery.TreatmentRecordSer)
                .ToList();

            var cbctsByFraction = new Dictionary<string, List<CbctImage>>(StringComparer.Ordinal);
            var unassigned = new List<CbctImage>();
            foreach (CbctImage cbct in cbctList)
            {
                DeliveryRecord next = cbct.Created.HasValue
                    ? treatments.FirstOrDefault(delivery => delivery.Start.Value >= cbct.Created.Value)
                    : null;
                if (next == null)
                {
                    unassigned.Add(cbct);
                    continue;
                }

                string key = FractionKey(next);
                List<CbctImage> list;
                if (!cbctsByFraction.TryGetValue(key, out list))
                    cbctsByFraction[key] = list = new List<CbctImage>();
                list.Add(cbct);
            }

            var rows = new List<RecordTimesRow>();
            foreach (PlanTimes plan in plans)
            {
                string planUid = NormalizeUid(plan.PlanUid);
                var fractions = treatments
                    .Where(delivery => !string.IsNullOrEmpty(planUid) && NormalizeUid(delivery.PlanUid) == planUid)
                    .GroupBy(FractionKey, StringComparer.Ordinal)
                    .Select(group => new
                    {
                        Key = group.Key,
                        Fraction = group.First().FractionNumber,
                        Start = group.Min(delivery => delivery.Start.Value),
                        End = group.Max(delivery => delivery.End)
                    })
                    .OrderBy(fraction => fraction.Start)
                    .ToList();

                if (fractions.Count == 0)
                {
                    rows.Add(new RecordTimesRow(plan, null, new CbctImage[0], null, null));
                    continue;
                }

                foreach (var fraction in fractions)
                {
                    List<CbctImage> fractionCbcts;
                    cbctsByFraction.TryGetValue(fraction.Key, out fractionCbcts);
                    rows.Add(new RecordTimesRow(plan, fraction.Fraction,
                        SortCbcts(fractionCbcts ?? new List<CbctImage>()), fraction.Start, fraction.End));
                }
            }

            return new RecordTimesTable(rows, SortCbcts(unassigned), true);
        }

        public static string FormatTimestamp(DateTime? value)
        {
            return value.HasValue ? value.Value.ToString(TimestampFormat, CultureInfo.InvariantCulture) : "";
        }

        /// <summary>The display cells of a row, in <see cref="Headers"/> order.</summary>
        public static string[] Cells(RecordTimesRow row, bool deliveriesAvailable)
        {
            if (row == null) throw new ArgumentNullException(nameof(row));
            PlanTimes plan = row.Plan;
            string cbct = deliveriesAvailable
                ? string.Join("; ", row.Cbcts.Select(image => FormatTimestamp(image.Created)))
                : NotAvailable;
            return new[]
            {
                plan.PlanId ?? "",
                plan.PlanningImageId ?? "",
                FormatTimestamp(plan.PlanningImageCreated),
                FormatTimestamp(plan.StructureSetModified),
                FormatTimestamp(plan.PlanCreated),
                FormatTimestamp(plan.PlanningApproved),
                FormatTimestamp(plan.TreatmentApproved),
                deliveriesAvailable
                    ? (row.Fraction.HasValue ? row.Fraction.Value.ToString(CultureInfo.InvariantCulture) : "")
                    : NotAvailable,
                cbct,
                deliveriesAvailable ? FormatTimestamp(row.TreatmentStart) : NotAvailable,
                deliveriesAvailable ? FormatTimestamp(row.TreatmentEnd) : NotAvailable
            };
        }

        /// <summary>The table as tab-separated text with a header line, for pasting into a spreadsheet.</summary>
        public static string ToTabSeparated(RecordTimesTable table)
        {
            if (table == null) throw new ArgumentNullException(nameof(table));
            var text = new StringBuilder();
            text.Append(string.Join("\t", Headers)).Append("\r\n");
            foreach (RecordTimesRow row in table.Rows)
            {
                text.Append(string.Join("\t", Cells(row, table.DeliveriesAvailable).Select(CleanCell))).Append("\r\n");
            }
            return text.ToString();
        }

        private static string CleanCell(string cell)
        {
            return (cell ?? "").Replace('\t', ' ').Replace('\r', ' ').Replace('\n', ' ');
        }

        // Partial treatments of one fraction share the fraction number. Without one, a treatment record is a fraction.
        private static string FractionKey(DeliveryRecord delivery)
        {
            string fraction = delivery.FractionNumber.HasValue
                ? "F" + delivery.FractionNumber.Value.ToString(CultureInfo.InvariantCulture)
                : "R" + delivery.TreatmentRecordSer.ToString(CultureInfo.InvariantCulture);
            return NormalizeUid(delivery.PlanUid) + "|" + fraction;
        }

        private static string NormalizeUid(string uid)
        {
            return (uid ?? "").Trim();
        }

        private static IReadOnlyList<CbctImage> SortCbcts(IEnumerable<CbctImage> cbcts)
        {
            return cbcts
                .OrderBy(cbct => cbct.Created.HasValue ? 0 : 1)
                .ThenBy(cbct => cbct.Created)
                .ThenBy(cbct => cbct.Id, StringComparer.OrdinalIgnoreCase)
                .ToList();
        }
    }
}
