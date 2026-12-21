"""Lab parameter dictionary for Family Health Central report parsing.

Each entry: key, display name, aliases (as printed on Indian lab reports),
typical unit, typical adult reference range, and a plausibility ceiling used
only to downgrade parse confidence (never to drop a value).
"""

# key, display, aliases, unit, ref_low, ref_high, plausible_max
_RAW = [
    # Diabetes / glucose
    ("hba1c", "HbA1c", ["HbA1c", "Hb A1c", "Glycated Haemoglobin", "Glycosylated Haemoglobin", "Glycated Hemoglobin"], "%", 4.0, 5.6, 20),
    ("glucose_fasting", "Glucose (Fasting)", ["Fasting Blood Sugar", "Fasting Plasma Glucose", "Glucose Fasting", "Fasting Glucose", "FBS", "Blood Sugar Fasting"], "mg/dL", 70, 99, 1500),
    ("glucose_pp", "Glucose (Post Prandial)", ["Post Prandial Blood Sugar", "Postprandial Glucose", "Glucose PP", "PP Blood Sugar", "PPBS", "2 Hour Post Prandial"], "mg/dL", 70, 140, 1500),
    ("glucose_random", "Glucose (Random)", ["Random Blood Sugar", "Glucose Random", "Random Glucose", "RBS"], "mg/dL", 70, 140, 1500),
    ("glucose", "Glucose", ["Blood Glucose", "Serum Glucose", "Plasma Glucose", "Glucose"], "mg/dL", 70, 140, 1500),
    # Lipid profile
    ("cholesterol_total", "Total Cholesterol", ["Total Cholesterol", "Cholesterol Total", "Serum Cholesterol", "Cholesterol"], "mg/dL", 0, 200, 1500),
    ("hdl", "HDL Cholesterol", ["HDL Cholesterol", "HDL-C", "HDL"], "mg/dL", 40, 60, 300),
    ("ldl", "LDL Cholesterol", ["LDL Cholesterol", "LDL-C", "LDL"], "mg/dL", 0, 100, 1000),
    ("triglycerides", "Triglycerides", ["Triglycerides", "Triglyceride", "TG"], "mg/dL", 0, 150, 5000),
    ("vldl", "VLDL Cholesterol", ["VLDL Cholesterol", "VLDL-C", "VLDL"], "mg/dL", 5, 40, 500),
    ("chol_hdl_ratio", "Cholesterol/HDL Ratio", ["Cholesterol/HDL Ratio", "Chol/HDL Ratio", "TC/HDL Ratio"], "ratio", 0, 4.5, 30),
    # Liver
    ("bilirubin_total", "Bilirubin (Total)", ["Bilirubin Total", "Total Bilirubin", "Bilirubin, Total", "S. Bilirubin"], "mg/dL", 0.1, 1.2, 60),
    ("bilirubin_direct", "Bilirubin (Direct)", ["Bilirubin Direct", "Direct Bilirubin", "Conjugated Bilirubin"], "mg/dL", 0.0, 0.3, 40),
    ("bilirubin_indirect", "Bilirubin (Indirect)", ["Bilirubin Indirect", "Indirect Bilirubin", "Unconjugated Bilirubin"], "mg/dL", 0.1, 1.0, 40),
    ("sgot_ast", "SGOT / AST", ["SGOT", "AST", "Aspartate Aminotransferase", "Aspartate Transaminase"], "U/L", 5, 40, 10000),
    ("sgpt_alt", "SGPT / ALT", ["SGPT", "ALT", "Alanine Aminotransferase", "Alanine Transaminase"], "U/L", 7, 56, 10000),
    ("alp", "Alkaline Phosphatase", ["Alkaline Phosphatase", "ALP"], "U/L", 40, 130, 5000),
    ("ggt", "GGT", ["Gamma Glutamyl Transferase", "GGT", "GGTP"], "U/L", 8, 61, 5000),
    ("albumin", "Albumin", ["Serum Albumin", "Albumin"], "g/dL", 3.5, 5.0, 10),
    ("total_protein", "Total Protein", ["Total Protein", "Serum Protein", "Protein Total"], "g/dL", 6.0, 8.3, 15),
    ("globulin", "Globulin", ["Globulin"], "g/dL", 2.0, 3.5, 10),
    ("ag_ratio", "A/G Ratio", ["A/G Ratio", "Albumin/Globulin Ratio", "AG Ratio"], "ratio", 1.0, 2.5, 10),
    # Kidney
    ("creatinine", "Creatinine", ["Serum Creatinine", "Creatinine"], "mg/dL", 0.6, 1.3, 20),
    ("urea", "Urea", ["Blood Urea", "Serum Urea", "Urea"], "mg/dL", 15, 40, 600),
    ("bun", "BUN", ["Blood Urea Nitrogen", "BUN"], "mg/dL", 7, 20, 300),
    ("uric_acid", "Uric Acid", ["Serum Uric Acid", "Uric Acid"], "mg/dL", 3.5, 7.2, 30),
    ("egfr", "eGFR", ["eGFR", "Estimated GFR", "GFR"], "mL/min/1.73m2", 60, 120, 250),
    # Electrolytes / minerals
    ("sodium", "Sodium", ["Serum Sodium", "Sodium"], "mmol/L", 135, 145, 200),
    ("potassium", "Potassium", ["Serum Potassium", "Potassium"], "mmol/L", 3.5, 5.1, 12),
    ("chloride", "Chloride", ["Serum Chloride", "Chloride"], "mmol/L", 98, 107, 160),
    ("calcium", "Calcium", ["Serum Calcium", "Total Calcium", "Calcium"], "mg/dL", 8.5, 10.5, 20),
    ("phosphorus", "Phosphorus", ["Serum Phosphorus", "Phosphorus", "Phosphate"], "mg/dL", 2.5, 4.5, 20),
    ("magnesium", "Magnesium", ["Serum Magnesium", "Magnesium"], "mg/dL", 1.7, 2.2, 10),
    # CBC
    ("haemoglobin", "Haemoglobin", ["Haemoglobin", "Hemoglobin", "Hb"], "g/dL", 12.0, 17.0, 25),
    ("rbc", "RBC Count", ["RBC Count", "Total RBC", "RBC", "Red Blood Cell Count"], "million/cumm", 4.0, 5.5, 10),
    ("wbc", "WBC / TLC", ["Total Leucocyte Count", "Total Leukocyte Count", "WBC Count", "TLC", "WBC", "Leucocyte Count"], "/cumm", 4000, 11000, 300000),
    ("platelets", "Platelet Count", ["Platelet Count", "Platelets", "PLT"], "/cumm", 150000, 450000, 2000000),
    ("hematocrit", "Hematocrit / PCV", ["Hematocrit", "Haematocrit", "Packed Cell Volume", "PCV", "HCT"], "%", 36, 50, 75),
    ("mcv", "MCV", ["MCV", "Mean Corpuscular Volume"], "fL", 80, 100, 160),
    ("mch", "MCH", ["MCH", "Mean Corpuscular Haemoglobin"], "pg", 27, 33, 60),
    ("mchc", "MCHC", ["MCHC"], "g/dL", 32, 36, 45),
    ("rdw", "RDW", ["RDW-CV", "RDW"], "%", 11.5, 14.5, 40),
    ("rdw_sd", "RDW-SD", ["RDW-SD", "RDW SD"], "fL", 35, 56, 120),
    ("neutrophils", "Neutrophils", ["Neutrophils", "Polymorphs"], "%", 40, 75, 100),
    ("lymphocytes", "Lymphocytes", ["Lymphocytes"], "%", 20, 45, 100),
    ("eosinophils", "Eosinophils", ["Eosinophils"], "%", 1, 6, 100),
    ("monocytes", "Monocytes", ["Monocytes"], "%", 2, 10, 100),
    ("basophils", "Basophils", ["Basophils"], "%", 0, 2, 100),
    ("mixed_differential", "Mixed (Differential)", ["Mixed Cells", "Mixed"], "%", 3, 15, 100),
    ("mpv", "MPV", ["Mean Platelet Volume", "MPV"], "fL", 6, 13, 30),
    ("pdw", "PDW", ["Platelet Distribution Width", "PDW"], "fL", 9, 17, 40),
    ("pct_plateletcrit", "PCT (Plateletcrit)", ["Plateletcrit", "PCT"], "%", 0.108, 0.282, 2),
    ("esr", "ESR", ["ESR", "Erythrocyte Sedimentation Rate"], "mm/hr", 0, 20, 200),
    ("crp", "CRP", ["C-Reactive Protein", "CRP"], "mg/L", 0, 6, 600),
    # Thyroid
    ("tsh", "TSH", ["TSH", "Thyroid Stimulating Hormone"], "uIU/mL", 0.4, 4.5, 200),
    ("t3_total", "T3 (Total)", ["Total T3", "T3 Total", "Triiodothyronine", "T3"], "ng/mL", 0.8, 2.0, 20),
    ("t4_total", "T4 (Total)", ["Total T4", "T4 Total", "Thyroxine", "T4"], "ug/dL", 5.0, 12.0, 40),
    ("free_t3", "Free T3", ["Free T3", "FT3"], "pg/mL", 2.0, 4.4, 30),
    ("free_t4", "Free T4", ["Free T4", "FT4"], "ng/dL", 0.8, 1.8, 15),
    # Vitamins / iron
    ("vitamin_d", "Vitamin D", ["Vitamin D Total", "25-OH Vitamin D", "Vitamin D3", "Vitamin D"], "ng/mL", 30, 100, 300),
    ("vitamin_b12", "Vitamin B12", ["Vitamin B12", "Vit B12", "B12"], "pg/mL", 200, 900, 5000),
    ("iron", "Serum Iron", ["Serum Iron", "Iron"], "ug/dL", 60, 170, 600),
    ("ferritin", "Ferritin", ["Serum Ferritin", "Ferritin"], "ng/mL", 20, 300, 10000),
    ("tibc", "TIBC", ["Total Iron Binding Capacity", "TIBC"], "ug/dL", 240, 450, 1000),
    ("folate", "Folate", ["Serum Folate", "Folic Acid", "Folate"], "ng/mL", 3.0, 17.0, 100),
    # Other blood
    ("psa", "PSA", ["Prostate Specific Antigen", "PSA"], "ng/mL", 0, 4.0, 500),
    ("homocysteine", "Homocysteine", ["Homocysteine"], "umol/L", 5, 15, 300),
    ("amylase", "Amylase", ["Serum Amylase", "Amylase"], "U/L", 30, 110, 5000),
    ("lipase", "Lipase", ["Serum Lipase", "Lipase"], "U/L", 0, 160, 10000),
    ("ldh", "LDH", ["Lactate Dehydrogenase", "LDH"], "U/L", 140, 280, 10000),
    ("cpk", "CPK", ["Creatine Phosphokinase", "CPK", "CK"], "U/L", 30, 200, 50000),
    ("inr", "INR", ["INR"], "ratio", 0.9, 1.2, 15),
    ("pt", "Prothrombin Time", ["Prothrombin Time", "PT"], "sec", 11, 13.5, 120),
    # Urine (numeric only)
    ("urine_ph", "Urine pH", ["Urine pH", "Reaction (pH)", "pH"], "", 4.5, 8.0, 14),
    ("urine_specific_gravity", "Urine Specific Gravity", ["Specific Gravity"], "", 1.005, 1.030, 1.10),
    ("urine_protein", "Urine Protein", ["Urine Protein", "Protein (Urine)"], "mg/dL", 0, 15, 5000),
    ("urine_glucose", "Urine Glucose", ["Urine Glucose", "Urine Sugar"], "mg/dL", 0, 15, 5000),
    ("urine_creatinine", "Urine Creatinine", ["Urine Creatinine"], "mg/dL", 20, 320, 2000),
    ("microalbumin", "Microalbumin (Urine)", ["Microalbumin", "Urine Albumin"], "mg/L", 0, 30, 5000),
    # Diabetes derived / absolute counts / ratios / iron (added 2026-12-21)
    ("estimated_average_glucose", "Estimated Average Glucose (eAG)", ["Estimated Average Glucose", "Mean Blood Glucose", "eAG"], "mg/dL", 70, 126, 600),
    ("ifcc_hba1c", "IFCC HbA1c", ["IFCC HbA1c"], "mmol/mol", 20, 42, 200),
    ("absolute_neutrophils", "Absolute Neutrophil Count", ["Absolute Neutrophil Count", "Absolute Neutrophils Count"], "10^3/uL", 2.0, 7.0, 100),
    ("absolute_lymphocytes", "Absolute Lymphocyte Count", ["Absolute Lymphocyte Count", "Absolute Lymphocytes Count"], "10^3/uL", 1.0, 3.0, 100),
    ("absolute_monocytes", "Absolute Monocyte Count", ["Absolute Monocyte Count", "Absolute Monocytes Count"], "10^3/uL", 0.2, 1.0, 50),
    ("absolute_eosinophils", "Absolute Eosinophils Count", ["Absolute Eosinophils Count", "Absolute Eosinophil Count"], "10^3/uL", 0.02, 0.5, 50),
    ("absolute_basophils", "Absolute Basophil Count", ["Absolute Basophil Count", "Absolute Basophils Count"], "10^3/uL", 0.0, 0.1, 20),
    ("rheumatoid_factor", "Rheumatoid Factor (RF)", ["Rheumatoid Factor", "RA Factor", "RF Test"], "IU/mL", 0, 18, 1000),
    ("urea_creatinine_ratio", "Urea / Creatinine Ratio", ["Urea / Creatinine Ratio", "Urea/Creatinine Ratio", "Urea Creatinine Ratio"], "Ratio", None, None, 500),
    ("bun_creatinine_ratio", "BUN / Creatinine Ratio", ["BUN / Creatinine Ratio", "BUN/Creatinine Ratio", "Bun/ Creatinine Ratio"], "Ratio", 10, 20, 200),
    ("sgot_sgpt_ratio", "SGOT/SGPT Ratio", ["SGOT/SGPT Ratio", "SGOT / SGPT Ratio", "AST/ALT Ratio"], "Ratio", 0.0, 3.5, 20),
    ("non_hdl_cholesterol", "Non HDL Cholesterol", ["Non HDL Cholesterol", "Non-HDL Cholesterol", "Non HDL-C"], "mg/dL", 0, 130, 1000),
    ("ldl_hdl_ratio", "LDL / HDL Ratio", ["LDL / HDL Cholesterol Ratio", "LDL/HDL Cholesterol Ratio", "LDL / HDL Ratio", "LDL/HDL Ratio"], "Ratio", 0, 3.5, 20),
    ("hdl_ldl_ratio", "HDL / LDL Ratio", ["HDL / LDL Cholesterol Ratio", "HDL/LDL Cholesterol Ratio", "HDL / LDL Ratio", "HDL/LDL Ratio"], "Ratio", None, None, 20),
    ("uibc", "UIBC", ["Unsaturated Iron Binding Capacity", "UIBC (Unsat. Iron Binding)", "UIBC"], "ug/dL", 120, 347, 1000),
    ("transferrin_saturation", "Transferrin Saturation", ["Transferrin Saturation", "% Transferrin Saturation"], "%", 13, 45, 100),
    ("transferrin", "Transferrin", ["Serum Transferrin", "Transferrin"], "mg/dL", 170, 370, 1000),
]

# Text-result parameters: key, display, aliases, normal_text
# (expected normal result; abnormal wording is flagged in app.py).
_TEXT_RAW = [
    ("hiv", "HIV", ["HIV I & II", "HIV 1 & 2", "HIV Antibody", "HIV"], "Negative"),
    ("hbsag", "HBsAg", ["HBsAg", "Hepatitis B Surface Antigen", "Australia Antigen"], "Negative"),
    ("hcv", "Anti-HCV", ["Anti HCV", "HCV Antibody", "Anti-HCV", "HCV"], "Negative"),
    ("vdrl", "VDRL", ["VDRL", "RPR"], "Negative"),
    ("pregnancy_test", "Urine Pregnancy Test", ["Urine Pregnancy Test", "Pregnancy Test", "UPT"], "Negative"),
    ("malaria_antigen", "Malaria Antigen", ["Malaria Antigen", "MP Antigen", "Malarial Parasite Antigen"], "Negative"),
    ("dengue_ns1", "Dengue NS1 Antigen", ["Dengue NS1 Antigen", "Dengue NS1", "NS1 Antigen"], "Negative"),
    ("dengue_igg", "Dengue IgG", ["Dengue IgG"], "Negative"),
    ("dengue_igm", "Dengue IgM", ["Dengue IgM"], "Negative"),
    ("widal", "Widal Test", ["Widal Test", "Widal"], "Negative"),
    ("sputum_afb", "Sputum AFB", ["Sputum AFB", "AFB Smear", "Sputum for AFB"], "Negative"),
    ("culture_result", "Culture Result", ["Culture & Sensitivity", "Culture and Sensitivity", "Culture Result", "Culture"], "No growth"),
    ("stool_occult_blood", "Stool Occult Blood", ["Stool Occult Blood", "Occult Blood"], "Negative"),
    ("urine_colour", "Urine Colour", ["Urine Colour", "Urine Color", "Colour (Urine)", "Color"], "Pale Yellow"),
    ("urine_appearance", "Urine Appearance", ["Urine Appearance", "Appearance"], "Clear"),
    ("urine_protein_qual", "Urine Protein (Qualitative)", ["Urine Albumin Qualitative", "Albumin (Urine)", "Protein (Qualitative)"], "Negative"),
    ("urine_glucose_qual", "Urine Sugar (Qualitative)", ["Urine Sugar Qualitative", "Sugar (Qualitative)"], "Negative"),
    ("urine_ketones", "Urine Ketones", ["Urine Ketones", "Ketone Bodies", "Ketones"], "Negative"),
    ("urine_blood", "Urine Blood", ["Urine Blood", "Blood (Urine)"], "Negative"),
    ("urine_bilirubin", "Urine Bilirubin", ["Urine Bilirubin", "Bilirubin (Urine)"], "Negative"),
    ("urine_urobilinogen", "Urine Urobilinogen", ["Urine Urobilinogen", "Urobilinogen"], "Normal"),
    ("urine_nitrite", "Urine Nitrite", ["Urine Nitrite", "Nitrite"], "Negative"),
    ("urine_leukocyte_esterase", "Urine Leukocyte Esterase", ["Leukocyte Esterase", "Urine Leukocyte Esterase"], "Negative"),
]

LAB_PARAMS = [
    {
        "key": key,
        "display": display,
        "aliases": aliases,
        "unit": unit,
        "ref_low": ref_low,
        "ref_high": ref_high,
        "plausible_max": plausible_max,
        "type": "numeric",
        "normal_text": None,
    }
    for key, display, aliases, unit, ref_low, ref_high, plausible_max in _RAW
] + [
    {
        "key": key,
        "display": display,
        "aliases": aliases,
        "unit": "",
        "ref_low": None,
        "ref_high": None,
        "plausible_max": None,
        "type": "text",
        "normal_text": normal_text,
    }
    for key, display, aliases, normal_text in _TEXT_RAW
]

PARAMS_BY_KEY = {p["key"]: p for p in LAB_PARAMS}
