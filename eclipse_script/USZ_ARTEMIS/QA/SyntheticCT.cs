using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using USZ_ARTEMIS.Configuration;
using USZ_ARTEMIS.Core.Report;
using USZ_ARTEMIS.Tools;
using VMS.TPS.Common.Model.API;

namespace USZ_ARTEMIS.QA
{
    internal class SyntheticCT
    {
        public static PlanSetup PreparePlan(ScriptContext context)
        {
            // Collect variables
            Patient patient = context.Patient;
            Course srcCourse = context.Course;
            PlanSetup srcPlan = context.PlanSetup;

            // Create the sCT QA course if needed
            Course qaCourse = USZ_ARTEMIS.Tools.Actions.CreateQaCourse(context, srcCourse);

            // Copy the orignal plan
            PlanSetup qaPlan = qaCourse.CopyPlanSetup(srcPlan);

            // Create the QA structure set
            StructureSet srcSS = patient.StructureSets.Single(st => st.Id == srcPlan.StructureSet.Id);
            StructureSet qaSS = srcSS.Image.CreateNewStructureSet();
            foreach (Structure srcStructure in srcSS.Structures)
            {
                Structure qaStructure = qaSS.AddStructure(srcStructure.DicomType, srcStructure.Id);
                qaStructure.SegmentVolume = srcStructure.SegmentVolume;
            }

            // Override body with water
            foreach (Structure structure in qaSS.Structures)
            {
                if (structure.DicomType.Equals("EXTERNAL")) // body has strcutre type EXTERNAL
                {
                    structure.SetAssignedHU(0);
                }
            }

            // Copy the original plan onto the new structure set
            string PlanId_New = "QW" + srcPlan.Id.Substring(2);
            StringBuilder outputDiagnstics = new StringBuilder("Type in the information about copied plan.");
            PlanSetup copiedPlan = qaCourse.CopyPlanSetup(srcPlan, qaSS, outputDiagnstics);
            copiedPlan.Id = PlanId_New;
            qaSS.Id = PlanId_New;

            return copiedPlan;

        }

        public static void RecalculatePlan(ScriptContext context, PlanSetup qaPlan)
        {
            PlanSetup srcPlan = context.PlanSetup;
            USZ_ARTEMIS.Tools.Actions.RecalculatePlan(context, srcPlan, qaPlan);

        }

        public static void CreatePDF(ScriptContext context, PlanSetup orgPlan, PlanSetup qaPlanQW)
        {
            //the script must me run on the original plan not the qa plan
            if (orgPlan.Id.StartsWith("QA_"))
            {
                System.Windows.Forms.MessageBox.Show("WARNING The selected plan is a QA plan. " +
                    "Please select the original plan to launch the script");
                return; //interrupt execution of the method
            }

            string FileName = USZ_ARTEMIS.Tools.ExtractData.GetPatientID(context) + "_" + orgPlan.Course.Id + "_" + orgPlan.Id + ".pdf";
            string PathNamePdf = Path.Combine(AppPaths.ReportsPdfFolder, FileName);

            // First page with basic information, always present

            string PatientID = USZ_ARTEMIS.Tools.ExtractData.GetPatientID(context);
            string PatientName = USZ_ARTEMIS.Tools.ExtractData.GetPatientName(context);
            string Oncologist = USZ_ARTEMIS.Tools.ExtractData.GetOncologist(context);
            string Physicist = USZ_ARTEMIS.Tools.ExtractData.GetPhysicist(context);


            string PlanCourse = USZ_ARTEMIS.Tools.ExtractData.GetCourse(context, orgPlan);
            string Plan = USZ_ARTEMIS.Tools.ExtractData.GetPlan(context, orgPlan);
            string StructureSet = USZ_ARTEMIS.Tools.ExtractData.GetStructureSet(context, orgPlan);
            string ImageDevice = USZ_ARTEMIS.Tools.ExtractData.GetImageDevice(context, orgPlan);
            string TreatmentMachine = USZ_ARTEMIS.Tools.ExtractData.GetTreatmentMachine(context, orgPlan);
            string PrescribedDose = USZ_ARTEMIS.Tools.ExtractData.GetPrescribedDose(context, orgPlan).ToString();
            string DosePerFraction = USZ_ARTEMIS.Tools.ExtractData.GetDosePerFraction(context, orgPlan);
            string NumberOfFractions = USZ_ARTEMIS.Tools.ExtractData.GetNumberOfFractions(context, orgPlan);
            string PTV = USZ_ARTEMIS.Tools.ExtractData.FindPTV(context, orgPlan).ToString();
            string Energy = USZ_ARTEMIS.Tools.ExtractData.GetEnergy(context, orgPlan);


            string TotalMU = USZ_ARTEMIS.Tools.ExtractData.GetTotalMu(orgPlan).ToString("0.000");
            string NormalizationValue = USZ_ARTEMIS.Tools.ExtractData.GetNormalizationValue(context, orgPlan);
            string NormalizationMode = USZ_ARTEMIS.Tools.ExtractData.GetNormalizationMode(context, orgPlan);

            DateTime today = DateTime.Now;

            var originalPlanLines = new List<string>
            {
                "Date : " + today.ToString(),
                "Patient ID : " + PatientID,
                "Patient Name : " + PatientName,
                "Oncologist : " + Oncologist,
                "Physicist : " + Physicist,
                "Course : " + PlanCourse,
                "Plan : " + Plan,
                "Document name : " + PlanCourse.Substring(0, 2) + Plan + " (Water)",
                "Structure Set : " + StructureSet,
                "Image Device : " + ImageDevice,
                "Treatment Machine : " + TreatmentMachine,
                "Prescribed Dose : " + PrescribedDose,
                "Dose Per Fraction : " + DosePerFraction,
                "Number Of Fractions : " + NumberOfFractions,
                "Target : " + PTV,
                "Energy : " + Energy,
                "Total MU : " + TotalMU,
                "Normalization Value : " + NormalizationValue,
                NormalizationMode,
            };

            // Page for water override

            PlanSetup qaPlanWater = qaPlanQW;
            string PlanCourseQW = USZ_ARTEMIS.Tools.ExtractData.GetCourse(context, qaPlanWater);
            string PlanQW = USZ_ARTEMIS.Tools.ExtractData.GetPlan(context, qaPlanWater);
            string StructureSetQW = USZ_ARTEMIS.Tools.ExtractData.GetStructureSet(context, qaPlanWater);
            string ImageDeviceQW = USZ_ARTEMIS.Tools.ExtractData.GetImageDevice(context, qaPlanWater);
            string TreatmentMachineQW = USZ_ARTEMIS.Tools.ExtractData.GetTreatmentMachine(context, qaPlanWater);
            string PrescribedDoseQW = USZ_ARTEMIS.Tools.ExtractData.GetPrescribedDose(context, qaPlanWater).ToString();
            string DosePerFractionQW = USZ_ARTEMIS.Tools.ExtractData.GetDosePerFraction(context, qaPlanWater);
            string NumberOfFractionsQW = USZ_ARTEMIS.Tools.ExtractData.GetNumberOfFractions(context, qaPlanWater);
            string PTVQW = USZ_ARTEMIS.Tools.ExtractData.FindPTV(context, qaPlanWater).ToString();
            string EnergyQW = USZ_ARTEMIS.Tools.ExtractData.GetEnergy(context, qaPlanWater);
            string TotalMUQW = USZ_ARTEMIS.Tools.ExtractData.GetTotalMu(qaPlanWater).ToString("0.000");
            double QWMUDifference = Math.Abs(USZ_ARTEMIS.Tools.ExtractData.GetTotalMu(orgPlan) - USZ_ARTEMIS.Tools.ExtractData.GetTotalMu(qaPlanWater));
            string QWMUDifferencestring = (USZ_ARTEMIS.Tools.ExtractData.GetTotalMu(orgPlan) - USZ_ARTEMIS.Tools.ExtractData.GetTotalMu(qaPlanWater)).ToString("0.000");
            string NormalizationValueQW = USZ_ARTEMIS.Tools.ExtractData.GetNormalizationValue(context, qaPlanWater);
            string NormalizationModeQW = USZ_ARTEMIS.Tools.ExtractData.GetNormalizationMode(context, qaPlanWater);

            if (USZ_ARTEMIS.Tools.ExtractData.GetPTVDmean(context, qaPlanWater) < 0.1) { System.Windows.Forms.MessageBox.Show("WARNING: The QA plan had no dose calculated yet. Perform QA and calculate dose first!"); }

            var waterPlanLines = new List<string>
            {
                "Date : " + today.ToString(),
                "Patient ID : " + PatientID,
                "Patient Name : " + PatientName,
                "Oncologist : " + Oncologist,
                "Physicist : " + Physicist,
                "Course Water Override : " + PlanCourseQW,
                "Plan Water Override : " + PlanQW,
                "Structure Set Water Override : " + StructureSetQW,
                "Image Device Water Override : " + ImageDeviceQW,
                "Treatment Machine Water Override : " + TreatmentMachineQW,
                "Prescribed Dose Water Override : " + PrescribedDoseQW,
                "Dose Per Fraction Water Override : " + DosePerFractionQW,
                "Number Of Fractions Water Override : " + NumberOfFractionsQW,
                "Target Water Override : " + PTVQW,
                "Energy Water Override : " + EnergyQW,
                "Total MU Water Override : " + TotalMUQW,
            };

            var waterPlanClosingLines = new List<string>
            {
                "Normalization Value Water Override : " + NormalizationValueQW,
                NormalizationModeQW,
            };

            var rows = new List<SyntheticCtRow>();

            double DMean = USZ_ARTEMIS.Tools.ExtractData.GetPTVDmean(context, orgPlan);
            double DMeanQW = USZ_ARTEMIS.Tools.ExtractData.GetPTVDmean(context, qaPlanWater);
            double DiffDmeanQW = DMeanQW - DMean;
            rows.Add(DoseRow(PTV, "Dmean [%]", DMean, DMeanQW, SyntheticCtReport.DmeanHighlight(DiffDmeanQW)));

            double DMax = USZ_ARTEMIS.Tools.ExtractData.GetPTVDmax(context, orgPlan);
            double DMaxQW = USZ_ARTEMIS.Tools.ExtractData.GetPTVDmax(context, qaPlanWater);
            rows.Add(DoseRow(PTV, "Dmax [%]", DMax, DMaxQW, SyntheticCtHighlight.None));

            double D03cc = USZ_ARTEMIS.Tools.ExtractData.GetPTVD03(context, orgPlan);
            double D03ccQW = USZ_ARTEMIS.Tools.ExtractData.GetPTVD03(context, qaPlanWater);
            rows.Add(DoseRow(PTV, "D0.03cc [%]", D03cc, D03ccQW, SyntheticCtHighlight.None));

            double D2 = USZ_ARTEMIS.Tools.ExtractData.GetPTVD2(context, orgPlan);
            double D2QW = USZ_ARTEMIS.Tools.ExtractData.GetPTVD2(context, qaPlanWater);
            rows.Add(DoseRow(PTV, "D2% [%]", D2, D2QW, SyntheticCtHighlight.None));

            double D95 = USZ_ARTEMIS.Tools.ExtractData.GetPTVD95(context, orgPlan);
            double D95QW = USZ_ARTEMIS.Tools.ExtractData.GetPTVD95(context, qaPlanWater);
            rows.Add(DoseRow(PTV, "D95% [%]", D95, D95QW, SyntheticCtHighlight.None));

            double D98 = USZ_ARTEMIS.Tools.ExtractData.GetPTVD98(context, orgPlan);
            double D98QW = USZ_ARTEMIS.Tools.ExtractData.GetPTVD98(context, qaPlanWater);
            rows.Add(DoseRow(PTV, "D98% [%]", D98, D98QW, SyntheticCtHighlight.None));

            if (orgPlan.GetClinicalGoals() != null && qaPlanWater.GetClinicalGoals() != null)
            {
                List<EvalClinicalGoals> EvalCG_QW = USZ_ARTEMIS.Tools.EvalClinicalGoals.GetClinicalGoals(context, orgPlan, qaPlanWater);

                foreach (EvalClinicalGoals goal in EvalCG_QW)
                {
                    rows.Add(new SyntheticCtRow(
                        goal.structureId,
                        goal.priority,
                        goal.objective,
                        goal.actualValue.ToString("0.00"),
                        goal.actualValueqa.ToString("0.00"),
                        goal.percDiff.ToString("0.00")));
                }
            }

            var report = new SyntheticCtReport(
                originalPlanLines,
                waterPlanLines,
                QWMUDifferencestring,
                SyntheticCtReport.IsMuDifferenceFlagged(QWMUDifference),
                waterPlanClosingLines,
                rows);

            // Throws if the file cannot be written, for example while the previous report is open in a viewer.
            File.WriteAllBytes(PathNamePdf, SyntheticCtReportPdf.Create(report, today));

            // Open the file for the user
            System.Diagnostics.Process.Start(PathNamePdf);

        }

        /// <summary>A PTV dose row: original value, water override value and their difference (water minus original).</summary>
        private static SyntheticCtRow DoseRow(string ptv, string objective, double original, double water, SyntheticCtHighlight highlight)
        {
            return new SyntheticCtRow(ptv, "", objective, original.ToString("0.00"), water.ToString("0.00"),
                (water - original).ToString("0.00"), highlight);
        }

    }
}
