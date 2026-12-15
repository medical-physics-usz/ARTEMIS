using System;
using System.Linq;
using USZ_ARTEMIS.Core.Timing;
using Xunit;

namespace USZ_ARTEMIS.Core.Tests.Timing;

public sealed class RecordTimesTests
{
    private static readonly DateTime Day = new DateTime(2026, 3, 2);

    private static PlanTimes Plan(string id, string uid) => new PlanTimes
    {
        PlanId = id,
        PlanUid = uid,
        PlanningImageId = "sCT_" + id,
        PlanningImageCreated = Day.AddHours(7),
        StructureSetModified = Day.AddHours(7.5),
        PlanCreated = Day.AddHours(8),
        PlanningApproved = Day.AddHours(8.5),
        TreatmentApproved = Day.AddHours(8.75)
    };

    private static DeliveryRecord Delivery(string planUid, int? fraction, double startHour, double endHour,
        long record = 1, string type = "TREATMENT") => new DeliveryRecord
    {
        TreatmentRecordSer = record,
        PlanUid = planUid,
        FractionNumber = fraction,
        DeliveryType = type,
        Start = Day.AddHours(startHour),
        End = Day.AddHours(endHour)
    };

    private static CbctImage Cbct(string id, double hour) => new CbctImage { Id = id, Created = Day.AddHours(hour) };

    [Fact]
    public void Interrupted_fraction_stays_one_row_from_first_start_to_last_end()
    {
        var plan = Plan("A", "1.2.3");
        var deliveries = new[]
        {
            Delivery("1.2.3", 1, 9.0, 9.05, record: 10),
            Delivery("1.2.3", 1, 9.2, 9.25, record: 11, type: "CONTINUATION")
        };

        var table = RecordTimes.Build(new[] { plan }, deliveries, new CbctImage[0]);

        var row = Assert.Single(table.Rows);
        Assert.Equal(1, row.Fraction);
        Assert.Equal(Day.AddHours(9.0), row.TreatmentStart);
        Assert.Equal(Day.AddHours(9.25), row.TreatmentEnd);
    }

    [Fact]
    public void Setup_verification_and_open_portal_images_are_not_treatment()
    {
        var plan = Plan("A", "1.2.3");
        var deliveries = new[]
        {
            Delivery("1.2.3", 1, 8.9, 8.91, type: "SETUP"),
            Delivery("1.2.3", 1, 8.92, 8.93, type: "VERIFICATION"),
            Delivery("1.2.3", 1, 8.94, 8.95, type: "open_portfilm"),
            Delivery("1.2.3", 1, 9.0, 9.1, type: "TREATMENT")
        };

        var row = Assert.Single(RecordTimes.Build(new[] { plan }, deliveries, new CbctImage[0]).Rows);

        Assert.Equal(Day.AddHours(9.0), row.TreatmentStart);
        Assert.Equal(Day.AddHours(9.1), row.TreatmentEnd);
        Assert.True(RecordTimes.IsTreatmentDelivery(null));
        Assert.True(RecordTimes.IsTreatmentDelivery("TRMT_PORTFILM"));
    }

    [Fact]
    public void Cbct_belongs_to_the_next_treatment_of_any_plan_of_the_patient()
    {
        var adapted = Plan("A", "1.2.3");
        var deliveries = new[]
        {
            Delivery("9.9.9", 1, 9.0, 9.1, record: 1),        // a plan in another course
            Delivery(" 1.2.3 ", 1, 11.0, 11.1, record: 2)     // ARIA may pad UIDs
        };
        var cbcts = new[] { Cbct("kVCBCT_1", 8.8), Cbct("kVCBCT_2", 10.8), Cbct("kVCBCT_3", 10.9) };

        var table = RecordTimes.Build(new[] { adapted }, deliveries, cbcts);

        var row = Assert.Single(table.Rows);
        Assert.Equal(new[] { "kVCBCT_2", "kVCBCT_3" }, row.Cbcts.Select(cbct => cbct.Id));
        Assert.Empty(table.UnassignedCbcts);
    }

    [Fact]
    public void Cbct_between_arcs_of_one_fraction_stays_with_that_fraction()
    {
        var plan = Plan("A", "1.2.3");
        var deliveries = new[]
        {
            Delivery("1.2.3", 1, 9.0, 9.05, record: 1),
            Delivery("1.2.3", 1, 9.2, 9.25, record: 1),
            Delivery("1.2.3", 2, 33.0, 33.1, record: 2)
        };
        var cbcts = new[] { Cbct("kVCBCT_pre", 8.9), Cbct("kVCBCT_intra", 9.1), Cbct("kVCBCT_next", 32.9) };

        var rows = RecordTimes.Build(new[] { plan }, deliveries, cbcts).Rows;

        Assert.Collection(rows,
            first => Assert.Equal(new[] { "kVCBCT_pre", "kVCBCT_intra" }, first.Cbcts.Select(cbct => cbct.Id)),
            second => Assert.Equal(new[] { "kVCBCT_next" }, second.Cbcts.Select(cbct => cbct.Id)));
    }

    [Fact]
    public void Cbcts_without_a_later_treatment_or_a_time_are_reported_unassigned()
    {
        var plan = Plan("A", "1.2.3");
        var deliveries = new[] { Delivery("1.2.3", 1, 9.0, 9.1) };
        var cbcts = new[] { new CbctImage { Id = "kVCBCT_untimed" }, Cbct("kVCBCT_today", 12.0) };

        var table = RecordTimes.Build(new[] { plan }, deliveries, cbcts);

        Assert.Empty(Assert.Single(table.Rows).Cbcts);
        Assert.Equal(new[] { "kVCBCT_today", "kVCBCT_untimed" }, table.UnassignedCbcts.Select(cbct => cbct.Id));
    }

    [Fact]
    public void Untreated_plan_keeps_one_row_with_empty_treatment_cells()
    {
        var table = RecordTimes.Build(new[] { Plan("A", "1.2.3") }, new DeliveryRecord[0], new CbctImage[0]);

        var cells = RecordTimes.Cells(Assert.Single(table.Rows), table.DeliveriesAvailable);

        Assert.Equal(RecordTimes.Headers.Count, cells.Length);
        Assert.Equal(new[] { "A", "sCT_A", "2026-03-02 07:00:00", "2026-03-02 07:30:00", "2026-03-02 08:00:00",
            "2026-03-02 08:30:00", "2026-03-02 08:45:00", "", "", "", "" }, cells);
    }

    [Fact]
    public void Unavailable_treatment_records_show_na_instead_of_blank()
    {
        var table = RecordTimes.Build(new[] { Plan("A", "1.2.3"), Plan("B", "4.5.6") }, null,
            new[] { Cbct("kVCBCT_1", 8.8) });

        Assert.False(table.DeliveriesAvailable);
        Assert.Equal(new[] { "A", "B" }, table.Rows.Select(row => row.Plan.PlanId));
        var cells = RecordTimes.Cells(table.Rows[0], table.DeliveriesAvailable);
        Assert.Equal(new[] { "n/a", "n/a", "n/a", "n/a" }, cells.Skip(7));
    }

    [Fact]
    public void Records_without_fraction_number_are_one_fraction_per_treatment_record()
    {
        var plan = Plan("A", "1.2.3");
        var deliveries = new[]
        {
            Delivery("1.2.3", null, 9.0, 9.1, record: 5),
            Delivery("1.2.3", null, 33.0, 33.1, record: 6),
            Delivery("1.2.3", null, 9.15, 9.2, record: 5)
        };

        var rows = RecordTimes.Build(new[] { plan }, deliveries, new CbctImage[0]).Rows;

        Assert.Equal(2, rows.Count);
        Assert.Equal(Day.AddHours(9.2), rows[0].TreatmentEnd);
        Assert.Null(rows[0].Fraction);
    }

    [Fact]
    public void Plan_without_uid_does_not_match_records_without_plan_uid()
    {
        var plan = Plan("A", null);
        var deliveries = new[] { Delivery(null, 1, 9.0, 9.1) };

        var row = Assert.Single(RecordTimes.Build(new[] { plan }, deliveries, new CbctImage[0]).Rows);

        Assert.Null(row.TreatmentStart);
    }

    [Theory]
    [InlineData("kVCBCT_01", "", true)]
    [InlineData("kvcbct_01", null, true)]
    [InlineData("CT_01", "CBCT", true)]
    [InlineData("CT_01", "DERIVED\\CONE BEAM", true)]
    [InlineData("sCT_A", "ORIGINAL\\PRIMARY\\AXIAL", false)]
    [InlineData(null, null, false)]
    public void Detects_cbcts_by_id_prefix_or_image_type(string? id, string? type, bool expected)
    {
        Assert.Equal(expected, RecordTimes.IsCbct(id, type));
    }

    [Fact]
    public void Tab_separated_copy_has_a_header_and_no_stray_separators()
    {
        var plan = Plan("A\tB", "1.2.3");
        var deliveries = new[] { Delivery("1.2.3", 3, 9.0, 9.1) };
        var cbcts = new[] { Cbct("kVCBCT_1", 8.8), Cbct("kVCBCT_2", 8.9) };

        string text = RecordTimes.ToTabSeparated(RecordTimes.Build(new[] { plan }, deliveries, cbcts));

        string[] lines = text.Split(new[] { "\r\n" }, StringSplitOptions.RemoveEmptyEntries);
        Assert.Equal(2, lines.Length);
        Assert.Equal(string.Join("\t", RecordTimes.Headers), lines[0]);
        string[] cells = lines[1].Split('\t');
        Assert.Equal(RecordTimes.Headers.Count, cells.Length);
        Assert.Equal("A B", cells[0]);
        Assert.Equal("3", cells[7]);
        Assert.Equal("2026-03-02 08:48:00; 2026-03-02 08:54:00", cells[8]);
    }
}
