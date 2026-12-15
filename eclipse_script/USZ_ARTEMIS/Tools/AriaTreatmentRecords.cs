using System;
using System.Collections.Generic;
using System.Data;
using System.Data.SqlClient;
using System.IO;
using System.Xml;
using System.Xml.Linq;
using USZ_ARTEMIS.Core.Timing;

namespace USZ_ARTEMIS.Tools
{
    /// <summary>
    /// Reads the patient's delivered radiations from the ARIA database (TreatmentRecord and RadiationHstry,
    /// ARIA database reference v13). The query only reads, and the patient ID is a parameter.
    /// </summary>
    internal static class AriaTreatmentRecords
    {
        private const string Query = @"
SELECT tr.TreatmentRecordSer, tr.PlanUID, rh.FractionNumber, rh.TreatmentDeliveryType,
       rh.TreatmentStartTime, rh.TreatmentEndTime
FROM dbo.Patient p
JOIN dbo.TreatmentRecord tr ON tr.PatientSer = p.PatientSer
JOIN dbo.RadiationHstry rh ON rh.TreatmentRecordSer = tr.TreatmentRecordSer
WHERE p.PatientId = @patientId";

        internal static List<DeliveryRecord> Read(string settingsPath, string patientId)
        {
            if (string.IsNullOrWhiteSpace(settingsPath))
                throw new InvalidOperationException(
                    "AriaDatabaseSettingsPath is not set in the ARTEMIS configuration.");
            if (string.IsNullOrWhiteSpace(patientId))
                throw new InvalidOperationException("No patient is open.");

            var records = new List<DeliveryRecord>();
            try
            {
                using (var connection = Open(settingsPath))
                using (var command = new SqlCommand(Query, connection))
                {
                    command.Parameters.Add("@patientId", SqlDbType.NVarChar, 64).Value = patientId;
                    using (var reader = command.ExecuteReader())
                    {
                        while (reader.Read())
                        {
                            records.Add(new DeliveryRecord
                            {
                                TreatmentRecordSer = Convert.ToInt64(reader.GetValue(0)),
                                PlanUid = reader.IsDBNull(1) ? null : reader.GetValue(1).ToString(),
                                FractionNumber = reader.IsDBNull(2) ? (int?)null : Convert.ToInt32(reader.GetValue(2)),
                                DeliveryType = reader.IsDBNull(3) ? null : reader.GetValue(3).ToString(),
                                Start = reader.IsDBNull(4) ? (DateTime?)null : Convert.ToDateTime(reader.GetValue(4)),
                                End = reader.IsDBNull(5) ? (DateTime?)null : Convert.ToDateTime(reader.GetValue(5))
                            });
                        }
                    }
                }
            }
            catch (SqlException error)
            {
                throw new InvalidOperationException(
                    "Could not read the treatment records from the ARIA database. " + error.Message, error);
            }
            return records;
        }

        /// <summary>
        /// Connects as the Eclipse user with Windows authentication, then activates the site's application role,
        /// which grants the read access. Server, database and role come from the shared settings file at run time.
        /// Pooling is off: a connection with an activated application role cannot be returned to the pool and reused.
        /// </summary>
        private static SqlConnection Open(string settingsPath)
        {
            XElement settings;
            try { settings = XDocument.Load(settingsPath).Root; }
            catch (Exception error) when (error is IOException || error is UnauthorizedAccessException || error is XmlException)
            {
                throw new InvalidOperationException("Could not read the ARIA database settings. " + error.Message, error);
            }
            if (settings == null) throw new InvalidOperationException("The ARIA database settings file is empty.");

            var builder = new SqlConnectionStringBuilder
            {
                DataSource = Setting(settings, "dbserver"),
                InitialCatalog = Setting(settings, "dbname"),
                IntegratedSecurity = true,
                ApplicationIntent = ApplicationIntent.ReadOnly,
                Pooling = false,
                ConnectTimeout = 10,
                ApplicationName = "USZ_ARTEMIS"
            };
            var connection = new SqlConnection(builder.ConnectionString);
            try
            {
                connection.Open();
                using (var role = new SqlCommand("sp_setapprole", connection) { CommandType = CommandType.StoredProcedure })
                {
                    role.Parameters.Add("@rolename", SqlDbType.NVarChar, 128).Value = Setting(settings, "approle");
                    role.Parameters.Add("@password", SqlDbType.NVarChar, 128).Value = Setting(settings, "approlepwd");
                    role.ExecuteNonQuery();
                }
                return connection;
            }
            catch
            {
                connection.Dispose();
                throw;
            }
        }

        private static string Setting(XElement settings, string name)
        {
            var value = settings.Element(name)?.Value;
            if (string.IsNullOrWhiteSpace(value))
                throw new InvalidOperationException($"The ARIA database settings file has no value for '{name}'.");
            return value.Trim();
        }
    }
}
