"""Every question Valley answers, as named Cypher. Shared by the CLI, the MCP server
and (as text) the browser app, so what a judge reads is what runs."""

from __future__ import annotations

CURRENT = 20261201

WHO_IS_STUCK = """
MATCH (d:AS {asn: $asn})<-[:DEPENDS_ON {snap: $snap}]-+(x:AS)
RETURN x.asn AS asn, x.name AS name, x.org AS org, x.cc AS cc,
       x.blast_radius AS also_strands, x.aspa AS publishes_aspa
ORDER BY also_strands DESC, asn
"""

STUCK_BY_COUNTRY = """
MATCH (d:AS {asn: $asn})<-[:DEPENDS_ON {snap: $snap}]-+(x:AS)
RETURN x.cc AS cc, count(*) AS networks ORDER BY networks DESC LIMIT 15
"""

SINGLE_POINTS = """
MATCH (a:AS) WHERE a.blast_radius >= $min
RETURN a.asn AS asn, a.name AS name, a.org AS org, a.cc AS cc, a.clique AS tier1,
       a.blast_radius AS strands, a.blast_radius_2019 AS strands_2019, a.aspa AS publishes_aspa
ORDER BY strands DESC LIMIT $limit
"""

DEPENDENCY_CHAIN = """
MATCH p = (x:AS {asn: $asn})-[:DEPENDS_ON {snap: $snap}]->*(top:AS)
WHERE NOT (top)-[:DEPENDS_ON {snap: $snap}]->()
RETURN [n IN nodes(p) | {asn: n.asn, name: n.name}] AS chain
"""

PROVIDERS_ASOF = """
MATCH (x:AS {asn: $asn})-[r:CUSTOMER_OF]->(p:AS) WHERE $snap IN r.snaps
RETURN p.asn AS asn, p.name AS name, p.aspa AS publishes_aspa ORDER BY asn
"""

LOOKUP = """
MATCH (a:AS)
WHERE a.asn = $asn OR toLower(a.name) CONTAINS toLower($text) OR toLower(a.org) CONTAINS toLower($text)
RETURN a.asn AS asn, a.name AS name, a.org AS org, a.cc AS cc,
       a.blast_radius AS strands, a.aspa AS publishes_aspa
ORDER BY strands DESC, asn LIMIT 15
"""

ASPA_DISAGREES = """
MATCH (c:AS)-[:ATTESTS]->(p:AS)
WHERE NOT EXISTS { MATCH (c)-[r:CUSTOMER_OF]->(p) WHERE $snap IN r.snaps }
OPTIONAL MATCH (c)-[pr:PEERS_WITH]-(p) WHERE $snap IN pr.snaps
RETURN c.asn AS customer, c.name AS customer_name, p.asn AS attested_provider,
       p.name AS provider_name, pr IS NOT NULL AS caida_says_peer
LIMIT $limit
"""

ASPA_GAP = """
MATCH (a:AS) WHERE a.blast_radius >= $min AND NOT a.aspa
RETURN a.asn AS asn, a.name AS name, a.blast_radius AS strands ORDER BY strands DESC LIMIT $limit
"""

INCIDENT = """
MATCH (i:Incident {id: $id})
OPTIONAL MATCH (i)-[:LEAKED_BY]->(l) OPTIONAL MATCH (i)-[:LEAKED_TO]->(t)
RETURN i {.*} AS incident, l.asn AS leaker, l.name AS leaker_name, t.asn AS leaked_to
"""

INCIDENT_STILL_ACCEPTED = """
MATCH (:Incident {id: $id})<-[:PART_OF]-(r:LeakedRoute)-[:ORIGINATED_BY]->(o:AS)
WHERE r.outcome_today <> 'Invalid'
WITH o, sum(r.n_prefixes) AS prefixes, collect(r)[0] AS example
RETURN o.asn AS origin, o.name AS name, prefixes, example.why AS why, example.path AS path
ORDER BY prefixes DESC LIMIT $limit
"""

INCIDENTS = """
MATCH (i:Incident)
OPTIONAL MATCH (i)-[:AFFECTS]->(a:AS)
WITH i, count(a) AS affects
RETURN i.id AS id, i.kind AS kind, i.title AS title, coalesce(i.created, i.started) AS at,
       i.author AS author, i.summary AS summary, affects
ORDER BY at DESC LIMIT $limit
"""

LIVE_STATS = """
MATCH (o:Observation)
RETURN count(o) AS observations,
       sum(CASE WHEN o.aspa = 'Invalid' THEN 1 ELSE 0 END) AS invalid,
       sum(CASE WHEN o.aspa = 'Unknown' THEN 1 ELSE 0 END) AS unknown,
       max(o.ts) AS last_ts
"""
