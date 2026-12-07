using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.Text;

namespace NinjaTrader.NinjaScript.AddOns.HKHokma.HKModel
{
    /// <summary>Raised when a text is not valid JSON.</summary>
    public sealed class HKHokmaJsonException : Exception
    {
        public HKHokmaJsonException(string message) : base(message) { }
    }

    /// <summary>JSON object that keeps the order in which keys were added.</summary>
    public sealed class HKJsonObject
    {
        private readonly Dictionary<string, object> map = new Dictionary<string, object>(StringComparer.Ordinal);
        private readonly List<string> keys = new List<string>();

        public int Count { get { return keys.Count; } }
        public IList<string> Keys { get { return keys.AsReadOnly(); } }

        public HKJsonObject Set(string key, object value)
        {
            if (!map.ContainsKey(key)) keys.Add(key);
            map[key] = value;
            return this;
        }

        /// <summary>Adds the value only when it has one: an absent figure is omitted, never written as 0.</summary>
        public HKJsonObject SetIf(string key, double? value)
        {
            if (value.HasValue && !double.IsNaN(value.Value) && !double.IsInfinity(value.Value)) Set(key, value.Value);
            return this;
        }

        public HKJsonObject SetIf(string key, string value)
        {
            if (!string.IsNullOrEmpty(value)) Set(key, value);
            return this;
        }

        public bool Has(string key) { return map.ContainsKey(key); }

        public object Get(string key)
        {
            object v;
            return map.TryGetValue(key, out v) ? v : null;
        }

        public string GetString(string key)
        {
            object v = Get(key);
            return v as string;
        }

        public double? GetDouble(string key)
        {
            object v = Get(key);
            if (v is long) return (double)(long)v;
            if (v is double) return (double)v;
            return null;
        }

        public long? GetLong(string key)
        {
            object v = Get(key);
            if (v is long) return (long)v;
            if (v is double)
            {
                double d = (double)v;
                if (d == Math.Floor(d) && Math.Abs(d) < 9e15) return (long)d;
            }
            return null;
        }

        public bool? GetBool(string key)
        {
            object v = Get(key);
            if (v is bool) return (bool)v;
            return null;
        }

        public HKJsonObject GetObject(string key) { return Get(key) as HKJsonObject; }

        public List<object> GetArray(string key) { return Get(key) as List<object>; }
    }

    /// <summary>Minimal JSON reader and writer. No dependencies, no reflection.</summary>
    public static class HKJson
    {
        private const int MaxDepth = 64;

        // ---------------------------------------------------------------- writer

        public static string Serialize(object value)
        {
            StringBuilder sb = new StringBuilder();
            Write(sb, value, 0);
            return sb.ToString();
        }

        private static void Write(StringBuilder sb, object value, int depth)
        {
            if (depth > MaxDepth) throw new HKHokmaJsonException("too deep");
            if (value == null) { sb.Append("null"); return; }
            string s = value as string;
            if (s != null) { WriteString(sb, s); return; }
            if (value is bool) { sb.Append((bool)value ? "true" : "false"); return; }
            if (value is int || value is long || value is short || value is byte || value is uint || value is ushort || value is sbyte)
            {
                sb.Append(Convert.ToString(value, CultureInfo.InvariantCulture));
                return;
            }
            if (value is ulong) { sb.Append(((ulong)value).ToString(CultureInfo.InvariantCulture)); return; }
            if (value is double || value is float || value is decimal)
            {
                double d = Convert.ToDouble(value, CultureInfo.InvariantCulture);
                if (double.IsNaN(d) || double.IsInfinity(d)) { sb.Append("null"); return; }
                sb.Append(d.ToString("R", CultureInfo.InvariantCulture));
                return;
            }
            HKJsonObject obj = value as HKJsonObject;
            if (obj != null)
            {
                sb.Append('{');
                bool first = true;
                foreach (string k in obj.Keys)
                {
                    if (!first) sb.Append(',');
                    first = false;
                    WriteString(sb, k);
                    sb.Append(':');
                    Write(sb, obj.Get(k), depth + 1);
                }
                sb.Append('}');
                return;
            }
            IDictionary<string, object> dict = value as IDictionary<string, object>;
            if (dict != null)
            {
                sb.Append('{');
                bool first = true;
                foreach (KeyValuePair<string, object> kv in dict)
                {
                    if (!first) sb.Append(',');
                    first = false;
                    WriteString(sb, kv.Key);
                    sb.Append(':');
                    Write(sb, kv.Value, depth + 1);
                }
                sb.Append('}');
                return;
            }
            IEnumerable list = value as IEnumerable;
            if (list != null)
            {
                sb.Append('[');
                bool first = true;
                foreach (object item in list)
                {
                    if (!first) sb.Append(',');
                    first = false;
                    Write(sb, item, depth + 1);
                }
                sb.Append(']');
                return;
            }
            throw new HKHokmaJsonException("unsupported type " + value.GetType().Name);
        }

        private static void WriteString(StringBuilder sb, string s)
        {
            sb.Append('"');
            for (int i = 0; i < s.Length; i++)
            {
                char c = s[i];
                switch (c)
                {
                    case '"': sb.Append("\\\""); break;
                    case '\\': sb.Append("\\\\"); break;
                    case '\n': sb.Append("\\n"); break;
                    case '\r': sb.Append("\\r"); break;
                    case '\t': sb.Append("\\t"); break;
                    case '\b': sb.Append("\\b"); break;
                    case '\f': sb.Append("\\f"); break;
                    default:
                        if (c < 0x20) sb.Append("\\u").Append(((int)c).ToString("x4", CultureInfo.InvariantCulture));
                        else sb.Append(c);
                        break;
                }
            }
            sb.Append('"');
        }

        // ---------------------------------------------------------------- reader

        /// <summary>Parses a JSON text. Objects become HKJsonObject, arrays List&lt;object&gt;, integers long, other numbers double.</summary>
        public static object Parse(string text)
        {
            if (text == null) throw new HKHokmaJsonException("null text");
            int pos = 0;
            SkipWs(text, ref pos);
            object v = ReadValue(text, ref pos, 0);
            SkipWs(text, ref pos);
            if (pos != text.Length) throw new HKHokmaJsonException("trailing data at " + pos);
            return v;
        }

        public static HKJsonObject ParseObject(string text)
        {
            HKJsonObject o = Parse(text) as HKJsonObject;
            if (o == null) throw new HKHokmaJsonException("expected an object");
            return o;
        }

        public static bool TryParseObject(string text, out HKJsonObject result)
        {
            result = null;
            try
            {
                result = ParseObject(text);
                return true;
            }
            catch (HKHokmaJsonException) { return false; }
        }

        private static void SkipWs(string t, ref int p)
        {
            while (p < t.Length && (t[p] == ' ' || t[p] == '\t' || t[p] == '\n' || t[p] == '\r')) p++;
        }

        private static object ReadValue(string t, ref int p, int depth)
        {
            if (depth > MaxDepth) throw new HKHokmaJsonException("too deep");
            if (p >= t.Length) throw new HKHokmaJsonException("unexpected end");
            char c = t[p];
            if (c == '{') return ReadObject(t, ref p, depth);
            if (c == '[') return ReadArray(t, ref p, depth);
            if (c == '"') return ReadString(t, ref p);
            if (c == 't') { Expect(t, ref p, "true"); return true; }
            if (c == 'f') { Expect(t, ref p, "false"); return false; }
            if (c == 'n') { Expect(t, ref p, "null"); return null; }
            if (c == '-' || (c >= '0' && c <= '9')) return ReadNumber(t, ref p);
            throw new HKHokmaJsonException("unexpected character at " + p);
        }

        private static void Expect(string t, ref int p, string word)
        {
            if (string.CompareOrdinal(t, p, word, 0, word.Length) != 0) throw new HKHokmaJsonException("bad literal at " + p);
            p += word.Length;
        }

        private static HKJsonObject ReadObject(string t, ref int p, int depth)
        {
            HKJsonObject o = new HKJsonObject();
            p++;
            SkipWs(t, ref p);
            if (p < t.Length && t[p] == '}') { p++; return o; }
            while (true)
            {
                SkipWs(t, ref p);
                if (p >= t.Length || t[p] != '"') throw new HKHokmaJsonException("expected key at " + p);
                string key = ReadString(t, ref p);
                SkipWs(t, ref p);
                if (p >= t.Length || t[p] != ':') throw new HKHokmaJsonException("expected ':' at " + p);
                p++;
                SkipWs(t, ref p);
                o.Set(key, ReadValue(t, ref p, depth + 1));
                SkipWs(t, ref p);
                if (p >= t.Length) throw new HKHokmaJsonException("unexpected end");
                if (t[p] == ',') { p++; continue; }
                if (t[p] == '}') { p++; return o; }
                throw new HKHokmaJsonException("expected ',' or '}' at " + p);
            }
        }

        private static List<object> ReadArray(string t, ref int p, int depth)
        {
            List<object> a = new List<object>();
            p++;
            SkipWs(t, ref p);
            if (p < t.Length && t[p] == ']') { p++; return a; }
            while (true)
            {
                SkipWs(t, ref p);
                a.Add(ReadValue(t, ref p, depth + 1));
                SkipWs(t, ref p);
                if (p >= t.Length) throw new HKHokmaJsonException("unexpected end");
                if (t[p] == ',') { p++; continue; }
                if (t[p] == ']') { p++; return a; }
                throw new HKHokmaJsonException("expected ',' or ']' at " + p);
            }
        }

        private static string ReadString(string t, ref int p)
        {
            StringBuilder sb = new StringBuilder();
            p++;
            while (true)
            {
                if (p >= t.Length) throw new HKHokmaJsonException("unterminated string");
                char c = t[p++];
                if (c == '"') return sb.ToString();
                if (c < 0x20) throw new HKHokmaJsonException("control character in string");
                if (c != '\\') { sb.Append(c); continue; }
                if (p >= t.Length) throw new HKHokmaJsonException("unterminated escape");
                char e = t[p++];
                switch (e)
                {
                    case '"': sb.Append('"'); break;
                    case '\\': sb.Append('\\'); break;
                    case '/': sb.Append('/'); break;
                    case 'b': sb.Append('\b'); break;
                    case 'f': sb.Append('\f'); break;
                    case 'n': sb.Append('\n'); break;
                    case 'r': sb.Append('\r'); break;
                    case 't': sb.Append('\t'); break;
                    case 'u':
                        if (p + 4 > t.Length) throw new HKHokmaJsonException("bad unicode escape");
                        int code;
                        if (!int.TryParse(t.Substring(p, 4), NumberStyles.AllowHexSpecifier, CultureInfo.InvariantCulture, out code))
                            throw new HKHokmaJsonException("bad unicode escape");
                        sb.Append((char)code);
                        p += 4;
                        break;
                    default: throw new HKHokmaJsonException("bad escape");
                }
            }
        }

        private static object ReadNumber(string t, ref int p)
        {
            int start = p;
            if (t[p] == '-') p++;
            bool isFloat = false;
            while (p < t.Length)
            {
                char c = t[p];
                if (c >= '0' && c <= '9') { p++; continue; }
                if (c == '.' || c == 'e' || c == 'E' || c == '+' || c == '-') { isFloat = true; p++; continue; }
                break;
            }
            string s = t.Substring(start, p - start);
            if (s.Length == 0 || s == "-") throw new HKHokmaJsonException("bad number at " + start);
            if (!isFloat)
            {
                long l;
                if (long.TryParse(s, NumberStyles.AllowLeadingSign, CultureInfo.InvariantCulture, out l)) return l;
            }
            double d;
            if (!double.TryParse(s, NumberStyles.Float, CultureInfo.InvariantCulture, out d)) throw new HKHokmaJsonException("bad number at " + start);
            return d;
        }
    }
}
