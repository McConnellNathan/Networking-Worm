# Background: self-propagating programs

A short primer on the concepts this project models, for readers new to the topic. It explains
the general ideas and how this project's benign simulation relates to them. It does not
describe how to build anything harmful, and the project contains no such capability.

## What a worm is

A worm is a self-contained program that copies itself across a network without needing a host
file or a person to carry each new copy. Its key properties:

- **Self-propagating**: it spreads on its own once running.
- **Standalone**: it does not attach itself to another program or document.
- **Network-aware**: it finds new targets itself.

Weaver et al., *A Taxonomy of Computer Worms* (2003), describe any worm along a few independent
axes:

| Axis | Question it answers | Examples |
| --- | --- | --- |
| Target discovery | How is the next host chosen? | Random scanning, local-subnet preference, a pre-built hit list, topology or contact lists, passive (waiting to be contacted) |
| Carrier | How does a copy get across? | A self-carried packet, embedded in existing traffic, a secondary channel |
| Activation | How does the new copy start? | Self-activating, scheduled, needing a person to open something |
| Payload | What does it do after arriving? | Nothing, or harmful actions |

## How this project models propagation

The simulation keeps only the *shape* of propagation and leaves out everything that makes real
worms dangerous:

- **Discovery is topology-based only.** A node may contact only the nodes it is linked to in the
  topology's `links`. There is no scanning of any kind.
- **The carrier is a benign protocol message.** An **infection** is a message between two
  cooperating experiment nodes that changes a health flag. No code is transferred and nothing
  is exploited ([infections/CONTRIBUTING.md](../infections/CONTRIBUTING.md)).
- **Activation is simulated.** On receiving an infection message, a node switches to infected
  and runs the topology's chosen infection behaviour, for example "tell every linked node".
- **There is no payload.**
- **Everything happens inside one VM with no network interface**
  ([architecture.md](architecture.md#containment-guarantees)).

What the project measures is how topology, segmentation and firewall rules change the *growth
curve* of propagation. It compares growth models (linear, quadratic, exponential, logistic)
across topologies ([analysis.md](analysis.md#growth-models)). The classic epidemic SI model
predicts the logistic curve for a well-connected population. The experiments test how closely
each topology follows it.

## Worms compared with other malware

| Type | Needs a host file or program? | Needs a person to spread? | Spreads over a network on its own? |
| --- | --- | --- | --- |
| **Worm** | No, standalone | No | Yes |
| **Virus** | Yes, attaches to another file or program | Usually (running or opening the infected file) | Not inherently |
| **Trojan** | No, disguised as something legitimate | Yes (a person runs it) | Not inherently |
| **Bot** | Not necessarily | Depends on how it was delivered | Often, once installed |

Many well-known examples are hybrids that combine worm-style spreading with other mechanisms,
which is why the categories blur.

## Classes of worm by spreading medium

- **Network worms** spread directly between networked services with no human action. This is
  the class whose growth this project simulates.
- **Email, messaging and file-sharing worms** rely on a person opening an attachment, link or
  file, so they spread more slowly.
- **Supply-chain worms** spread through software distribution channels, such as package
  registries or extension marketplaces, rather than between hosts directly.

## Further reading

- N. Weaver, V. Paxson, S. Staniford, R. Cunningham, "A Taxonomy of Computer Worms", ACM WORM
  2003.
- S. Staniford, V. Paxson, N. Weaver, "How to 0wn the Internet in Your Spare Time", USENIX
  Security 2002, on epidemic models of worm growth.
- [CAIDA: Code-Red worm telescope dataset](https://catalog.caida.org/dataset/telescope_codered_worm),
  measured real-world propagation.
- [P. Porras, H. Saidi, V. Yegneswaran, "A Foray into Conficker's Logic and Rendezvous Points", USENIX LEET 2009](https://www.usenix.org/legacy/event/leet09/tech/full_papers/porras/porras_html/index2.html).
- [A. Kak, Purdue lecture notes on viruses and worms](https://engineering.purdue.edu/kak/compsec/NewLectures/Lecture22.pdf).
- [Krebs on Security](https://krebsonsecurity.com/), incident reporting.
