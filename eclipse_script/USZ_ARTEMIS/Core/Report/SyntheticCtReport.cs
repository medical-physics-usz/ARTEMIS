using System;
using System.Collections.Generic;
using System.Linq;

namespace USZ_ARTEMIS.Core.Report
{
    /// <summary>How the difference cell of a row in the sCT PSQA table is coloured.</summary>
    public enum SyntheticCtHighlight
    {
        /// <summary>No judgement: white background.</summary>
        None,

        /// <summary>Within tolerance: green background.</summary>
        Pass,

        /// <summary>Outside tolerance: red background.</summary>
        Fail
    }

    /// <summary>One row of the water body mask override table.</summary>
    public sealed class SyntheticCtRow
    {
        public SyntheticCtRow(
            string structure,
            string priority,
            string objective,
            string originalValue,
            string waterValue,
            string difference,
            SyntheticCtHighlight highlight = SyntheticCtHighlight.None)
        {
            Cells = new[] { structure ?? "", priority ?? "", objective ?? "", originalValue ?? "", waterValue ?? "", difference ?? "" };
            Highlight = highlight;
        }

        /// <summary>Structure, priority, objective, original value, water override value and difference.</summary>
        public IReadOnlyList<string> Cells { get; }

        public SyntheticCtHighlight Highlight { get; }
    }

    /// <summary>
    /// The contents of the sCT PSQA report: the original plan on the first page, the plan with the body overridden
    /// to water on the second, followed by the comparison table. The values are already formatted.
    /// </summary>
    public sealed class SyntheticCtReport
    {
        public const string Title = "REPORT PSQA DOSE CALCULATION FOR sCT";
        public const string TableTitle = "Water Body Mask Override";
        public const string MuDifferenceLabel = "Difference of MU with respect to original plan : ";

        /// <summary>An absolute MU difference above this is printed in bold red.</summary>
        public const double MuDifferenceThreshold = 0.5;

        /// <summary>The PTV Dmean difference (water minus original) passes from this value ...</summary>
        public const double DmeanLowerLimit = -1.0;

        /// <summary>... up to and including this value.</summary>
        public const double DmeanUpperLimit = 4.0;

        public static readonly IReadOnlyList<string> TableHeaders = new[]
        {
            "Structure", "Priority", "Objective", "ActualValue", "ActualValue QW", "Difference [%]"
        };

        /// <param name="originalPlanLines">Lines of the first page, below the title.</param>
        /// <param name="waterPlanLines">Lines of the second page, above the MU difference.</param>
        /// <param name="muDifference">The formatted MU difference, original minus water override.</param>
        /// <param name="muDifferenceFlagged">Print the MU difference in bold red.</param>
        /// <param name="waterPlanClosingLines">Lines between the MU difference and the table.</param>
        /// <param name="rows">Rows of the comparison table.</param>
        public SyntheticCtReport(
            IEnumerable<string> originalPlanLines,
            IEnumerable<string> waterPlanLines,
            string muDifference,
            bool muDifferenceFlagged,
            IEnumerable<string> waterPlanClosingLines,
            IEnumerable<SyntheticCtRow> rows)
        {
            OriginalPlanLines = ToList(originalPlanLines, nameof(originalPlanLines));
            WaterPlanLines = ToList(waterPlanLines, nameof(waterPlanLines));
            MuDifference = muDifference ?? "";
            MuDifferenceFlagged = muDifferenceFlagged;
            WaterPlanClosingLines = ToList(waterPlanClosingLines, nameof(waterPlanClosingLines));
            if (rows == null)
                throw new ArgumentNullException(nameof(rows));
            Rows = rows.ToList();
            if (Rows.Any(row => row == null))
                throw new ArgumentException("The table contains a null row.", nameof(rows));
        }

        public IReadOnlyList<string> OriginalPlanLines { get; }

        public IReadOnlyList<string> WaterPlanLines { get; }

        public string MuDifference { get; }

        public bool MuDifferenceFlagged { get; }

        public IReadOnlyList<string> WaterPlanClosingLines { get; }

        public IReadOnlyList<SyntheticCtRow> Rows { get; }

        /// <summary>True if the absolute MU difference is above the threshold or is not a number.</summary>
        public static bool IsMuDifferenceFlagged(double absoluteDifference) =>
            double.IsNaN(absoluteDifference) || absoluteDifference > MuDifferenceThreshold;

        /// <summary>Pass if the PTV Dmean difference lies within the limits, inclusive; otherwise (also NaN) fail.</summary>
        public static SyntheticCtHighlight DmeanHighlight(double difference) =>
            difference >= DmeanLowerLimit && difference <= DmeanUpperLimit
                ? SyntheticCtHighlight.Pass
                : SyntheticCtHighlight.Fail;

        private static IReadOnlyList<string> ToList(IEnumerable<string> lines, string name)
        {
            if (lines == null)
                throw new ArgumentNullException(name);
            return lines.Select(line => line ?? "").ToList();
        }
    }
}
