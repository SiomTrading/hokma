using System;
using System.Collections.Generic;

namespace NinjaTrader.NinjaScript.AddOns.HKHokma
{
    /// <summary>The version of this AddOn, written once. Goes in hello.addon_version and is checked against the activation.</summary>
    public static class HKAddonVersion
    {
        /// <summary>Semver major.minor.patch.</summary>
        public const string Current = "1.0.0";

        /// <summary>Reads "major.minor.patch". False when the text is not three whole numbers.</summary>
        public static bool TryParse(string text, out int[] parts)
        {
            parts = null;
            if (string.IsNullOrEmpty(text)) return false;
            string[] pieces = text.Trim().Split('.');
            if (pieces.Length != 3) return false;
            int[] result = new int[3];
            for (int i = 0; i < 3; i++)
            {
                int n;
                if (!int.TryParse(pieces[i], System.Globalization.NumberStyles.None, System.Globalization.CultureInfo.InvariantCulture, out n)) return false;
                result[i] = n;
            }
            parts = result;
            return true;
        }

        /// <summary>-1, 0 or 1. Text that is not a version counts as the lowest version.</summary>
        public static int Compare(string a, string b)
        {
            int[] pa;
            int[] pb;
            bool okA = TryParse(a, out pa);
            bool okB = TryParse(b, out pb);
            if (!okA && !okB) return 0;
            if (!okA) return -1;
            if (!okB) return 1;
            for (int i = 0; i < 3; i++)
            {
                if (pa[i] < pb[i]) return -1;
                if (pa[i] > pb[i]) return 1;
            }
            return 0;
        }

        /// <summary>True when this version may operate: not below the minimum and not in the blocked list.</summary>
        public static bool IsAllowed(string version, string minVersion, IEnumerable<string> blocked)
        {
            if (!string.IsNullOrEmpty(minVersion) && Compare(version, minVersion) < 0) return false;
            if (blocked != null)
            {
                foreach (string b in blocked)
                    if (Compare(version, b) == 0 && !string.IsNullOrEmpty(b)) return false;
            }
            return true;
        }
    }
}
