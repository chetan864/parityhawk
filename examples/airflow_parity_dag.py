"""Airflow: run ParityHawk after the load, every day, during a parallel run.

Put pair files in /opt/airflow/parity/pairs/. Each one can use ${RUN_DATE}, e.g.
    where: "business_date = DATE '${RUN_DATE}'"
The task fails when anything is MISMATCH or EXPLAINED-but-not-accepted.
"""
import pendulum
from airflow import DAG
from airflow.operators.bash import BashOperator

with DAG(
    dag_id="parityhawk_daily_parity",
    start_date=pendulum.datetime(2026, 12, 1, tz="UTC"),
    schedule="0 6 * * *",
    catchup=False,
    tags=["migration", "parity"],
) as dag:
    BashOperator(
        task_id="parity_check_all_tables",
        bash_command=(
            "parityhawk run-all /opt/airflow/parity/pairs "
            "--out /opt/airflow/parity/reports/{{ ds }}"
        ),
        env={
            "RUN_DATE": "{{ ds }}",
            # Keep passwords in Airflow Variables or a secrets backend, never in files:
            "SNOWFLAKE_PASSWORD": "{{ var.value.snowflake_password }}",
            "ORACLE_PASSWORD": "{{ var.value.oracle_password }}",
            # Optional alert (verdict and counts only, no data):
            # "PARITYHAWK_WEBHOOK": "{{ var.value.parity_slack_webhook }}",
        },
        append_env=True,
    )
