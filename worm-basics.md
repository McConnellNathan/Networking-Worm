# Worm Basics

A quick-reference primer on worms for the team, covering core concepts before diving into our own containment/propagation experiments. This shit is really hard to research to be honest with y'all, all AI flags any questions and a lot of source code is not original and reversed engineered and is also hard to find... FUCK YOU GOOGLE I WANT TO SEE MY DAMN  WORMS! But this is written to the best of my ability of what I've managed to gather thus far along with some helpful (I think at least) resources listed in the end that aren't just decade old research papers which are so BOOOOORING to read. 

---

## 1. What Is a Worm?

A worm is a self-contained program that replicates itself across a network without requiring a host file or human action to carry each new copy. All of that functionality is within the worm code itself. Once a host is infected it tries to find replicate itself by gaining access to another host and sending itself to that target essentially. This is the most important "technical" aspect of worms so I'll leave it to the next section to talk about common propegation methods. But so long as that basic model is followed it's a worm. 

Key properties:

- **Self-propagating** — Pretty self explanitory, it propigates itself. I've seen this via network related methods which we will hone in on but also even mass message spam or a worm which spread itself via skype? (Didn't look to much into it but thought it was funny)

- **Standalone** — It is quite common for malware to be "injected" into the host system via DLL injection or the like. What this means is that the virus attaches itself to another program and hides itself such that when that program is ran the virus runs alongside it with the same privledges as well. This is why Windows viruses are generally more common as if you wanted escalated privledges for a program you need to manually `sudo` it need to be intentional about that. So that what does it do instead? GREAT QUESTION! Well the OS still needs to perform an action on the code itself so some finagling is needed still to tell the CPU to run the thing. The first method ties in with propegation so I'll breifly mention it, basically remote execution, if you propegate via getting a reverse shell setup on the next victim host you can just directly execute from there, shrimple as. The other and more common method is via buffer overflows or some way to direct an *already running program* to return to the start of your handy dandy worm and begin execution. Take for example a server which is already running and listening for network packets. If that network packet is able to corrupt the server side memory such that after processing the packet instead of returning to the start of the listening loop it returns to the beginning of the worm or shell code, bada bing bada boom the server runs that code none the wiser it has just been WORMED. The specifics of buffer overflow techniques are application specific and honestly is a blindspot I have. We probably need to decide on what hijacking technique will work on our virtualized network to get it working. 


- **Network-aware** — It actively discovers new targets (scanning an IP range, walking a contact/peer list, exploiting a listening service, etc.).

A useful mental model, from Weaver et al.'s *"A Taxonomy of Computer Worms"*, is that every worm can be described along a few independent axes:

- **Target discovery** — how it finds the next victim (random scanning, local-subnet scanning, hit-list, topology/contact-list based, passive).
- **Carrier** — how the exploit/payload actually gets transferred (self-carried packet, embedded in existing network traffic, secondary channel).
- **Activation** — how the new copy starts running (human-activated, scheduled, self-activating).
- **Payload** — what it does after infecting (nothing, data destruction, backdoor, DoS participation, etc.).

For our project, we're deliberately isolating just the first three axes and explicitly excluding any real payload for safety purposes, don't want to get ARRESTED now do we? 

---

## 2. How Worms Spread

Propagation generally breaks down into two steps that repeat on every infected host. Essentially phase one is **finding targets**. The method of how we choose the next victim. Then after that has been selected the worm works on **getting a  copy running on the new host**, this bleeds a bit into the standalone point above but basically how to run the worm code and what interfaces do we have access to, in order to target another (usually network based interfaces and what we are focusing on primarily).

### Finding targets (discovery strategies)

- **Random scanning** — Pick IP addresses... wait for it... at random and probe them. Shrimple, but wastes a lot of effort probing unreachable/unused addresses. In fact there are famous worms that even fuck up this part i.e. Slammer, which had a weird bug that limited it's true "random" range so it didn't even scope the entire possible range (dumbass). This is the easiest and problem what we're gonna do, as I believe it's the most common from what I've seen. 

- **Local-preference scanning** — Bias random scanning toward addresses in the same subnet as the infected host, on the assumption that nearby hosts are more likely to be reachable/vulnerable. This is the more sane approach, usually aim to target big enterprise level networks and something we can adapt to after expiremntations to see how the behavior changes. 

- **Hit-list scanning** — The worm starts with (or is seeded with) a pre-built list of likely-vulnerable targets, so the early spread isn't slowed down by blind scanning. Have read about this in articles have yet to see it in source code worms but thoguht it's worth mentioning. 

- **Topology/contact-list based** — Use information already on the infected host (address book, known peers, ARP table) to find the next target. Email worms like ILOVEYOU worked this way, this is the most interesting method and something I'd like to look more into, as the methods seem pretty complex for how to actually automate the process of getting the required information and extracting what exactly you need. 

- **Passive propagation** — rather than actively scanning, the worm waits for a victim to come to it then... JUMP! I like to call this one the snake virus instead of a worm because it makes sense to me mentally. 

### Getting a copy running on the new host (carrier + activation)

- **Exploiting a vulnerable listening service** — Sending a crafted packet that exploits a buffer overflow (as mentioned above) in a service that's already running, so the worm's code executes without any user action (Examples of this are Slammer, Blaster (funny ass name btw), Sasser, Conficker).

- **Riding existing network traffic/protocols** — Infected email attachments, infected documents sent over normal channels, where a human has to open/run something for the next copy to activate. I've even seen an attachment which can be run the moment you click to open and load in the email (think it's patched now) without any other user input, quite scary.

NOTE: The scanning/exploit style worms above are self-activating however, email-style worms generally need a human to open the attachment, which makes them slower to spread and kinda hard to automate on our end as well in the massive virtualized network we got going on. 


---

## 3. Worms vs. Viruses vs. Other Malware

Believe it or not there are difference between these terms, I myself used them interchangably but the acamemics and nerds on Reddit are gonna catch you on this so LISTEN UP or FOREVER BE HUMILIATED:

***BIG UPS CLAUDE FOR FIXING ME A TABLE USED TO LOOK SO MUCH UGLIER***

| Type | Needs a host file/program? | Needs human action to spread? | Spreads over a network on its own? |
|---|---|---|---|
| **Worm** | No — standalone | No | Yes |
| **Virus** | Yes — attaches to/infects another file or program | Usually yes (run the infected program, open the infected document) | No, not inherently |
| **Trojan** | No — disguised as something legitimate | Yes (user runs it, believing it's legitimate) | No, not inherently |
| **Botnet client / bot** | Not necessarily | Depends on how it's initially delivered | Often yes, once installed (via worm-like propagation or C2 commands) |


- A virus needs something else to execute it, keyword here is *something else* outside of itself. It inserts its code into another program or document, and only spreads when that host file is copied/run/shared. A worm doesn't need no host file at all! A damn proud and independent worm it is. This line does get a little blurry in the case of the email atachement worms such as ILOVEYOU but I think since 

- A trojan doesn't try to spread itself... kinda. It relies entirely on tricking a person into running it once, and is usually more targeted because of this. It becomes "worm-like" only if its payload includes worm functionality (Think a horse with many paracitic worms which sprout out of it's dead corpse... yeah...). The difference between trojan techniques and other injection esque techniques is a bit blurry to me even now so that is another missing insight of mine.

- Many well-known "worms" are technically hybrids, and is why the line is blurry and hard to keep track of. Conficker and Mirai both include worm-style self-propagation as one stage, combined with other mechanisms once a host is infected, but that is precisely why they are so devistating as well. 

---

## 4. Notable Historical Examples

TODO... eventually


## 5. Classes of Worms

Worms have sort of architypes we can attribute to them based on a multitude of behavioral 

- **Network/Internet worms** — These guys travel by directly scanning and exploiting listening network services ran on servers or even in the background of some host machine (think like a VPN you run on your laptop). No human action needed in terms of aiding in the proliferation of the worm, all of it is strictly through network interfaces. This is ideally what our worm will be as you know... this is a NETWORKS class. The other ones below are just for funzies if you'd like to know the other possibilities. 

- **Email worms** — These fellas are kinda weird in the sense that they blur the line as propegation is directly related to attachments or links in email, relying on a human opening/running something. But fuck it we can bend the rules a bit, as technically the actual propegation is still outside of the user's control, you can think of it as the user starting the actual "START PROPEGATION" button so we still count it as independently spreading. Slower to spread, but effective because it bypasses network-level defenses entirely.

- **IM / chat worms** — Erm... email worms but links sent through SMS or whatever chat program you want... straightforward. 

- **File-sharing / P2P worms** — Disguise themselves as popular files on peer-to-peer networks. If you've ever used TOR before these are the files you have watch out for. Once again like the email worms but just through online forums and sketchy pirate websites. Some of these are hybrids of network worms where they try to propegate on the host's (whoever downloaded the file) local network to spread throughout the LAN but I don't really think these should be classified as worms in my opinoin but wtf do I know.

- **IN MY FINDINGS THERE ARE JUST A CLASS OF WORM WHICH IS BASICALLY LIKE THE EMAIL WORM BUT THORUGH DIFFERENT MEDIA AND SOURCES IN WHICH IT INITIALLY SPREADS THROUGH I FEEL YOU GET THE POINT AT THIS STAGE SO i WILL BE SKIPPING THAT**

- **Supply-chain / ecosystem worms** — A newer class that spreads by infecting packages/extensions in a software distribution ecosystem (package registries, extension marketplaces) rather than attacking hosts directly. A good example is the GlassWorm which I linked below but since this is a pretty recent worm not much information is publically viewable and my damn claude blocks any further investigation into these... sowwy.

## 6. Usefull Resources / Source Code

### Formal Academic Papers

### General Websites

#### Exploit & Sample Catalogs
- [vx-underground](https://vx-underground.org/)
- [MalwareBazaar](https://bazaar.abuse.ch/browse/)
- [theZoo](https://github.com/ytisf/theZoo/tree/master/malware/Source/Original)

#### Articles & Research Write-ups
- [Krebs on Security](https://krebsonsecurity.com/)
- [Malpedia](https://malpedia.caad.fkie.fraunhofer.de/)
- [Dark Forums](https://darkforums.as/)
- [Perdue Malware Lecture Notes](https://engineering.purdue.edu/kak/compsec/NewLectures/Lecture22.pdf)


### Cool Case Studies/Source Code I Found
#### GlassWorm
Really cool recent occurance of a worm causing issues. Advanced obfuscations techniques used here which I don't quite know if we can recreate but, it'd be cool if we tried.

[I'm gonna... i'm gonna wooooooorm](https://s3.us-east-005.backblazeb2.com/vx-underground-main/Malware%20Analysis/2025/2025-10-18%20-%20GlassWorm%20First%20Self-Propagating%20Worm%20Using%20Invisible%20Code%20Hits%20OpenVSX%20Marketplace/Paper/2025-10-18%20-%20GlassWorm%20First%20Self-Propagating%20Worm%20Using%20Invisible%20Code%20Hits%20OpenVSX%20Marketplace.pdf?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Credential=005e2c099359ccf0000000004%2F20261006%2Fus-east-1%2Fs3%2Faws4_request&X-Amz-Date=20261006T015956Z&X-Amz-Expires=3600&X-Amz-SignedHeaders=host&X-Amz-Signature=93771ed9e1e71155ca02f17f858ac0bf36c28ad9cc88dc0f2542ae12adec87e4)

#### Morris Worm
THE industry standard worm. One of the few with clean source code in C and one which has been cited in SO MANY DAMN TEXTBOOKS AND ARTICLES. 

[I'M WOOOORMING, THE WORMS WRITHE AND SQUIRM AROUND ME](https://github.com/arialdomartini/morris-worm)

#### Code Red Worm
Cool worm which was pretty catastrophic. Previously all I knew about it was that it was named after Mountain Dew Code Red because the dude that found it was drinking it when he fingerprinted it. Stupid ass name... anyways pretty cool nonetheless. 

[OH GOD THE WORM IS EVERYWHERE](https://www.micsymposium.org/mics_2004/Bajaj.pdf)

[WORMS IN MY HEAD WORMS IN MY HANDS I CAN'T ESCAPE IT](https://catalog.caida.org/dataset/telescope_codered_worm)

#### Conficker Worm
I'll be honest still need to read though these so don't know much about it outside of it's promenence and importance. 

[SHE WORM ON MY WORM UNTIL I WORM](https://github.com/itaymigdal/malware-analysis-writeups/blob/main/Conficker/Conficker.md)

[DAD I'M A WORM AND I'M TIRED OF PRETENDING I'M NOT](https://www.usenix.org/legacy/event/leet09/tech/full_papers/porras/porras_html/index2.html)

#### WannaCry Worm
Yes... I do... all the time. Anyways really cool classic worm the story behind it is even crazier, linked a neat video below along with the other analysis of the worm. Should def watch.

[THEY SAY I'VE GONE INSANE, BUT THEY DON'T SEE THE WORMS](https://medium.com/@yogeshojha/reverse-engineering-wannacry-ransomware-using-ghidra-finding-the-killswitch-a212807e9354)

[A WORM KILLED MY MOM, I CAN'T LET THEM GET AWAY](https://github.com/J4NN0/wannacry-ish)

[WORM WORM WE ARE THE WORMS, CREATORS OF LIFE ITSELF HEED OUR CALL](https://www.youtube.com/watch?v=I5Wxh-rCzrY)
