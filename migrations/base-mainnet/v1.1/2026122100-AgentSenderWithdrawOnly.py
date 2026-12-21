from scripts.utils.migration import Migration


def migrate(migration: Migration):
    migration.log.h2("AgentSenderWithdrawOnly")
    hq = migration.get_contract("UndyHq")
    migration.deploy(
        "AgentSenderWithdrawOnly",
        hq,
        migration.blueprint.INTEGRATION_ADDYS["AGENT_OWNER"],
        migration.blueprint.PARAMS["UNDY_HQ_MIN_GOV_TIMELOCK"],
        migration.blueprint.PARAMS["UNDY_HQ_MAX_GOV_TIMELOCK"],
    )
