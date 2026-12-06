"""Architecture diagram for the EKS lab in landing zone mode (ADR-0029).

Renders docs/architecture-lz.png with official AWS and Kubernetes icons
(mingrammer diagrams) and the official Cilium icon from the CNCF artwork repo
(docs/icons/). Run from the repo root: python3 docs/diagram_lz.py (needs
graphviz `dot` on PATH).

Colours: green = the operator path (images copied into an ECR mirror, the API
reached through an SSM tunnel), grey = egress through the landing zone's
transit gateway and Network Firewall, red = the landing zone's own forensics
runbook, which contained the R2 baseline before the lab's responder was ever
switched on. The runbook lives in the security account and belongs to the
landing zone, so it is drawn apart from the lab.
"""
import os

from diagrams import Cluster, Diagram, Edge
from diagrams.aws.compute import EC2, ECR, EKS
from diagrams.aws.integration import Eventbridge, StepFunctions
from diagrams.aws.management import SystemsManager
from diagrams.aws.network import Endpoint, NATGateway, NetworkFirewall, TransitGateway
from diagrams.aws.security import KMS, Guardduty
from diagrams.aws.storage import S3
from diagrams.custom import Custom
from diagrams.k8s.compute import Pod
from diagrams.onprem.client import User
from diagrams.onprem.network import Internet

HERE = os.path.dirname(os.path.abspath(__file__))
CILIUM = os.path.join(HERE, "icons", "cilium.png")

graph_attrs = {"fontsize": "13", "bgcolor": "white", "pad": "0.5", "nodesep": "0.55", "ranksep": "1.0", "splines": "spline"}
node_attrs = {"fontsize": "11"}
lz_owned = {"style": "dotted", "color": "gray50", "fontcolor": "gray30", "bgcolor": "#f2f2f2"}

operator = {"color": "forestgreen", "fontcolor": "darkgreen", "penwidth": "2"}
egress = {"color": "gray40", "fontcolor": "gray30", "penwidth": "2"}
threat = {"color": "firebrick", "fontcolor": "firebrick", "penwidth": "2"}
denied = {"color": "gray55", "fontcolor": "gray40", "style": "dashed"}

with Diagram(
    "EKS lab in landing zone mode: operator path (green), governed egress (grey), LZ forensics (red)",
    filename="docs/architecture-lz",
    show=False,
    direction="LR",
    graph_attr=graph_attrs,
    node_attr=node_attrs,
):
    laptop = User("operator machine\nhelm, crane, kubectl")
    upstream = Internet("docker.io, ghcr.io,\nquay.io, registry.k8s.io")

    with Cluster("prod account"):
        mirror = ECR("ECR mirror\n49 images, IMMUTABLE")
        ssm = SystemsManager("Session Manager\nport forward")

        with Cluster("LZ prod VPC (no NAT, no IGW)"):
            tunnel = EC2("tunnel host\nt3.nano")
            with Cluster("EKS 1.36, private endpoint only\n(Cilium ENI, Karpenter, Argo CD)"):
                eks = EKS("control plane")
                cilium = Custom("Cilium", CILIUM)
                nodes = Pod("system + Karpenter\nnodes, 53 pods")
            endpoints = Endpoint("LZ endpoints\necr, s3, sts, ssm ...")
            eks_auth = Endpoint("eks-auth\n(lab-owned)")

    with Cluster("network account (landing zone)", graph_attr=lz_owned):
        tgw = TransitGateway("transit gateway")
        firewall = NetworkFirewall("Network Firewall\nallow .amazonaws.com")
        nat = NATGateway("hub NAT")

    with Cluster("security account (landing zone)", graph_attr=lz_owned):
        guardduty = Guardduty("GuardDuty\nruntime finding")
        bus = Eventbridge("cross-account bus")
        runbook = StepFunctions("forensics runbook\n(aws-incident-forensics)")
        evidence = S3("evidence bucket")
        key = KMS("evidence key")

    # Operator path: images are copied in ahead of time, the API is reached through SSM.
    laptop >> Edge(label="crane copy, anonymous", **operator) >> mirror
    laptop >> Edge(label="kubectl via tls-server-name", **operator) >> ssm >> Edge(**operator) >> tunnel
    tunnel >> Edge(label="443", **operator) >> eks
    mirror >> Edge(label="every pull", **operator) >> nodes
    nodes - Edge(style="invis") - cilium
    nodes >> Edge(label="Pod Identity", **operator) >> eks_auth
    nodes >> Edge(**operator) >> endpoints

    # Governed egress: everything else leaves through the hub and its allowlist.
    nodes >> Edge(label="egress", **egress) >> tgw >> Edge(**egress) >> firewall >> Edge(**egress) >> nat
    firewall >> Edge(label="denied", **denied) >> upstream

    # The landing zone answers a runtime threat at the EC2 layer.
    nodes >> Edge(label="R2 C2 DNS", **threat) >> guardduty >> Edge(**threat) >> bus >> Edge(**threat) >> runbook
    runbook >> Edge(label="prod-quarantine SG", **threat) >> nodes
    runbook >> Edge(label="encrypted snapshot", **threat) >> evidence
    evidence - Edge(style="invis") - key
