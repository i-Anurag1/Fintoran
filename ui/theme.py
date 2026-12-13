import streamlit as st


def apply():
    st.markdown(
        """<style>
        :root {
            --fintoran-blue: #2563EB;
            --fintoran-blue-dark: #1D4ED8;
            --fintoran-emerald: #059669;
            --fintoran-amber: #D97706;
            --fintoran-rose: #E11D48;
            --fintoran-text: #111827;
            --fintoran-muted: #667085;
            --fintoran-border: #E4E7EC;
            --fintoran-surface: #FFFFFF;
            --fintoran-background: #F8FAFC;
        }

        .stApp { background: var(--fintoran-background); }
        .block-container,
        [data-testid="stAppViewContainer"] .main .block-container {
            max-width: 1320px;
            padding-top: 2.75rem !important;
            padding-bottom: 2.5rem;
            overflow: visible !important;
        }

        .fintoran-brand {
            color: var(--fintoran-text);
            font-size: 1.95rem;
            font-weight: 750;
            line-height: 1.3;
            letter-spacing: -0.045em;
            margin: 0;
        }

        .fintoran-auth-brand {
            text-align: center;
            margin: 0 auto 0.5rem auto;
            min-height: 2.75rem;
            display: flex;
            align-items: center;
            justify-content: center;
        }

        .fintoran-auth-tagline {
            color: var(--fintoran-muted);
            font-size: 0.92rem;
            line-height: 1.5;
            text-align: center;
            max-width: 620px;
            margin: 0 auto 1.4rem auto;
        }

        [data-testid="stVerticalBlockBorderWrapper"] {
            background: var(--fintoran-surface);
            border-color: var(--fintoran-border);
            border-radius: 14px;
            box-shadow: 0 2px 8px rgba(16, 24, 40, 0.04);
            padding: 0.35rem 0.5rem;
        }

        [data-testid="stTextInput"] input {
            min-height: 2.6rem;
            border-radius: 9px;
            border-color: #D0D5DD;
        }

        [data-testid="stTextInput"] input:focus {
            border-color: var(--fintoran-blue);
            box-shadow: 0 0 0 1px var(--fintoran-blue);
        }

        [data-testid="stFormSubmitButton"] button {
            min-height: 2.8rem;
            border-radius: 9px;
            font-weight: 650;
            margin-top: 0.35rem;
        }

        div[data-testid="stMetric"] {
            border: 1px solid var(--fintoran-border);
            border-radius: 12px;
            padding: 0.75rem 0.9rem;
            background: var(--fintoran-surface);
        }

        .source-card {
            border: 1px solid var(--fintoran-border);
            border-radius: 10px;
            padding: 12px 14px;
            margin: 8px 0;
            background: var(--fintoran-surface);
        }

        .verified-pill {
            display: inline-block;
            font-size: 0.78rem;
            font-weight: 600;
            padding: 2px 10px;
            border-radius: 999px;
            background: #ECFDF5;
            color: #065F46;
            border: 1px solid #A7F3D0;
            margin-top: 4px;
        }

        .verified-pill-warn {
            display: inline-block;
            font-size: 0.78rem;
            font-weight: 600;
            padding: 2px 10px;
            border-radius: 999px;
            background: #FFFBEB;
            color: #92400E;
            border: 1px solid #FDE68A;
            margin-top: 4px;
        }

        .alert-high {
            border-left: 4px solid var(--fintoran-rose);
            background: #FFF1F2;
            padding: 10px 14px;
            border-radius: 8px;
            margin-bottom: 8px;
        }

        .alert-medium {
            border-left: 4px solid var(--fintoran-amber);
            background: #FFFBEB;
            padding: 10px 14px;
            border-radius: 8px;
            margin-bottom: 8px;
        }

        @media (max-width: 700px) {
            .block-container,
            [data-testid="stAppViewContainer"] .main .block-container {
                padding-left: 1rem;
                padding-right: 1rem;
                padding-top: 2.25rem !important;
            }
            .fintoran-brand { font-size: 1.7rem; }
        }
        </style>""",
        unsafe_allow_html=True,
    )
