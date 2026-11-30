from resource_registry.db import connect

with connect() as conn:
    print("资源总数：", conn.execute("SELECT COUNT(*) FROM resources").fetchone()[0])
    print("\n按一级域统计：")
    for r in conn.execute("SELECT domain_code, domain_name, COUNT(*) n FROM resources GROUP BY domain_code, domain_name ORDER BY domain_code"):
        print(f"{r['domain_code']} {r['domain_name']}: {r['n']}")
    print("\n按接入状态统计：")
    for r in conn.execute("SELECT connector_status, COUNT(*) n FROM resources GROUP BY connector_status"):
        print(f"{r['connector_status']}: {r['n']}")
