# ruff: noqa: E501  (the catalogue is one topic per line, as the board reads it)
"""The Community guide's ready-made topics (D-COMMUNITY-GUIDE, owner 2026-12-18).

Everyday facts owners ask about that the governing documents don't hold: trash day,
utilities, the township, taxes, snow, mail, schools, safety. Every community gets the
same topics; each board fills in its own answers (``GuideEntry``), and Acorn answers from
the filled ones. Topics marked with a pack (``pa``) belong to a state; the others are core.

Facts only: a rule (where cans are kept, parking, fences) stays in the governing documents.
Nothing here is an answer: a ``hint`` tells the board where to look, never what to write.

Each topic line: ``key | title | fields | run by | sample questions | pack | check months | hint``
(fields and questions separated by ``;``; empty pack is core; empty months is 12).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Field:
    key: str
    label: str


@dataclass(frozen=True)
class Topic:
    key: str
    section: str
    title: str
    fields: tuple[Field, ...]
    runner: str  # who usually runs it ("Township", "Hauler"): a placeholder, never an answer
    asks: tuple[str, ...]
    pack: str = ""  # "" core, "pa" Pennsylvania
    check_months: int = 12
    hint: str = ""
    words: frozenset = field(default_factory=frozenset)


@dataclass(frozen=True)
class Section:
    key: str
    title: str
    blurb: str


PACKS = {"pa": "Pennsylvania"}

_TEXT = """
# trash | Trash and recycling | Pickup days, recycling, bulk items and drop-offs
trash_day | Trash pickup | Pickup day;Cans out by;Hauler;Hauler phone;Website | Township or hauler | When is trash day?;What time do they pick up trash?;Who picks up our garbage? | | 12 | Your township office knows whether it contracts one hauler for every home or each home picks its own.
recycling | Recycling | Pickup day;How often;Sorted or all in one bin;What goes in;What stays out | Hauler | Is recycling every week?;Can I recycle glass?;Do pizza boxes go in recycling? | | 12 |
trash_holidays | Holiday schedule | Holidays that move pickup;How pickup shifts | Hauler | Is trash late this week?;Do they pick up on Thanksgiving? | | 1 | Check this one every month: haulers post holiday changes late.
trash_cans | Cans and bins | Who supplies them;Sizes;Broken or stolen can;Extra can cost | Hauler | My trash can is cracked, who replaces it?;Can I get a bigger recycling bin? | | 12 |
trash_missed | Missed pickup | Who to call;How soon they come back | Hauler | They skipped my house, what do I do?;Who do I call about a missed pickup? | | 12 |
trash_cost | Who pays for trash | How it's paid;Yearly cost | Township, HOA or hauler | Is trash included in my dues?;Why did I get a trash bill? | | 12 |
bulk_items | Bulk items | How to book;Limits;Cost | Hauler | How do I get rid of an old couch?;How do I throw out a mattress? | | 12 |
appliances | Appliances | How to book;Cost | Hauler | How do I get rid of an old fridge?;Will they take a washing machine? | | 12 |
electronics | Electronics | Drop-off sites or events;How to register | County | Can I throw out an old TV?;Where do I recycle a laptop? | pa | 12 | Pennsylvania doesn't allow TVs and computers in the trash; the county recycling office runs collection events.
hazardous_waste | Household hazardous waste | Collection dates;Sites;How to register | County | Where do I take old paint?;How do I get rid of chemicals or batteries? | | 12 |
yard_waste | Yard waste and leaves | Pickup or drop-off;Season;Bags or loose;What's not taken | Township | Do they take grass clippings?;When is leaf pickup?;Where can I take leaves? | | 12 |
christmas_trees | Christmas trees | Pickup weeks or drop-off;How to set out | Township or hauler | When do they take Christmas trees? | | 12 |
dumpsters | Construction debris and dumpsters | Where debris goes;Street dumpster permit | Township | Can I put a dumpster in my driveway?;Where does construction debris go? | | 12 |
medicines | Medicines and sharps | Take-back locations;Dates | County or police | Where can I drop off old medicine?;How do I get rid of needles? | | 12 |
composting | Composting | Program or drop-off site | Township | Is there a compost drop-off? | | 12 |
# utilities | Utilities | Electric, gas, water, sewer and internet
electric | Electric company | Company;Outage line;Customer service;Website | Utility | Who's my electric company?;The power is out, who do I call? | | 12 |
electric_choice | Choosing an electric supplier | How it works;Where to compare | State | Can I pick a cheaper electric supplier? | pa | 12 | Pennsylvania lets you choose the supplier while the utility still delivers the power.
gas | Natural gas | Company;Emergency number;Customer service;Website | Utility | Do we have gas?;I smell gas, what do I do?;Who's the gas company? | | 12 |
water | Water | Company or authority;Phone;Billing;Main break or emergency number | Water authority | Who do I pay for water?;Who do I call about low water pressure? | | 12 |
sewer | Sewer | Public sewer or septic;Who bills it;Backup or emergency number | Sewer authority | Who bills sewer?;My sewer is backing up, who do I call? | | 12 |
water_shutoff | Water shutoff and meter | Where the shutoff is;Who reads the meter | Water authority | Where's my water shutoff? | | 12 |
internet | Internet, cable and fiber | Providers;Notes | Providers | What internet can I get here?;Is there fiber internet? | | 12 |
propane | Propane and heating oil | Suppliers | Suppliers | Who delivers propane here? | | 12 |
utility_transfer | Starting and stopping service | How to transfer each utility | Utilities | How do I put the electric in my name?;How do I set up water when I move in? | | 12 |
dig_safe | Call before you dig | Who to call;Notice needed | State | Do I need to call before digging?;Do I need to call before planting a tree? | pa | 12 | Pennsylvania One Call is 811.
street_lights | Street lights | Who owns them;How to report one out | HOA or utility | The street light by my house is out, who fixes it? | | 12 | The utility's pole number, on a tag on the pole, speeds up a report.
stormwater_fee | Stormwater fee | Whether one is billed;How it's set | Township | What's this stormwater fee on my bill? | | 12 |
solar | Solar connections | Utility approval steps | Utility | How do I connect solar panels to the grid? | | 12 | The panels themselves also need the HOA's architectural approval.
ev_charging | Home EV charging | Rebates;Permit | Utility or township | Are there rebates for a home car charger? | | 12 |
# township | Township and local rules | Permits, burning, noise and parking
township | Our township | Name;Office address;Hours;Phone;Website | Township | What township are we in?;Where's the township office? | | 12 |
township_meetings | Township meetings | Which board;When and where | Township | When do the township supervisors meet? | | 12 |
permits | Building permits | When one is needed;How to apply;Contact | Township | Do I need a permit for a deck?;Do I need a permit for a shed? | | 12 | The HOA's architectural approval is separate and also needed.
zoning | Zoning and setbacks | Zoning officer;Zoning map | Township | How close to the property line can I build? | | 12 |
code_complaints | Code complaints | How to report to the township | Township | Who do I call about a neighbor's tall grass? | | 12 |
resale_inspection | Use and occupancy at sale | Required or not;Cost;Lead time | Township | Do I need an inspection to sell my house? | pa | 12 | Many Pennsylvania townships require a use and occupancy inspection before a sale closes.
rental_license | Rental license | Required or not;How to apply | Township | Do I need a license to rent my house? | | 12 |
home_business | Home businesses | What zoning allows | Township | Can I run a business from home? | | 12 |
yard_sales | Yard and garage sales | Township permit;Community sale date | Township or HOA | Is there a community yard sale?;Do I need a permit for a garage sale? | | 12 |
burning | Open burning and fire pits | What may be burned;Hours;Permit;Distance from buildings | Township | Can I burn leaves?;Are fire pits allowed? | | 12 |
fireworks | Fireworks | What's allowed;Township limits | State and township | Can I set off fireworks? | pa | 12 |
noise | Noise | Quiet hours | Township | What are the quiet hours? | | 12 |
street_parking | Street parking | Overnight rules;Snow emergency rules | Township | Can I park on the street overnight? | | 12 |
signs | Signs | Township sign rules | Township | Can I put up a yard sign? | | 12 |
pools | Pools and hot tubs | Permit;Fence and barrier rules | Township | Do I need a fence around a pool? | | 12 |
street_trees | Trees by the street | Who owns them;Who to ask | Township | Can I take down the tree by the road? | | 12 |
officials | Elected officials | Township;County;State representative;State senator | Public offices | Who's our state representative? | | 12 |
# taxes | Taxes and county | Property tax, homestead and local taxes
property_tax | Property tax bills | Which bills;When they come;Discount, face and penalty periods | Tax collector | When are property taxes due?;Is there a discount for paying early? | pa | 12 | Pennsylvania bills have a discount period, a face period and a penalty period.
tax_collector | Tax collector | Name;Address;Phone;How to pay | Tax collector | Who do I pay property taxes to? | | 12 |
homestead | Homestead exclusion | How to apply;Deadline;Office | County | How do I lower my school taxes?;What is the homestead exclusion? | pa | 12 | Applications go to the county assessment office by March 1.
assessment | Assessment and appeals | Office;Phone;Appeal deadline | County | How do I appeal my assessment? | | 12 |
earned_income_tax | Local earned income tax | Collector;Phone;Website | Tax collection district | Who do I file local income tax with? | pa | 12 |
local_services_tax | Local services tax | Rate;Who collects | Township | What's the local services tax? | pa | 12 |
tax_rebate | Property tax and rent rebate | Who qualifies;How to apply | State | Is there a tax break for seniors? | pa | 12 |
deeds | Deeds and records | Office;How to get a copy | County | Where do I get a copy of my deed? | | 12 |
voting | Voting | Election office;Polling place;How to register | County | Where do I vote?;How do I register to vote? | | 12 |
# roads | Roads, snow and sidewalks | Who plows, sidewalk snow and potholes
street_ownership | Who owns the streets | Which streets;Owner | Township or HOA | Are our roads private?;Who owns our streets? | | 12 |
plowing | Street plowing | Who plows;Order of streets;Report a missed street | Township or HOA | When will our street be plowed?;Who plows our street? | | 12 |
sidewalk_snow | Sidewalk snow | Owner's duty;Hours after a storm | Township | Do I have to shovel the sidewalk? | | 12 |
plow_mailbox | Mailbox hit by a plow | Who repairs it;How to report | Township or HOA | The plow knocked over my mailbox, who pays? | | 12 |
snow_parking | Snow emergency parking | When cars must be off the street | Township | Where do I park during a snowstorm? | | 12 |
potholes | Potholes and road repair | How to report;Contact | Township or state | Who do I tell about a pothole? | | 12 |
road_signs | Street and stop signs | How to report damage or ask for a sign | Township | Can we get a stop sign? | | 12 |
speeding | Speeding and traffic | Who to call;Traffic calming requests | Police or township | Cars speed down our street, who can help? | | 12 |
sidewalk_repair | Sidewalk and curb repair | Owner or township;How to report | Township | Who fixes a cracked sidewalk? | | 12 |
state_roads | State roads | Which roads;How to report | State | Who fixes the main road outside? | pa | 12 | PennDOT looks after state routes.
road_closures | Road closures and detours | Where notices are posted | Township or state | Why is the road closed? | | 12 |
# mail | Mail and packages | Mailbox keys and the post office
mailboxes | Mailboxes | Cluster box or curbside;Who maintains them | Post office or HOA | Who fixes our mailbox? | | 12 |
mailbox_keys | Mailbox keys | New owner keys;Lost keys | Post office | I just moved in, how do I get a mailbox key?;I lost my mailbox key | | 12 |
post_office | Post office | Address;Hours;Phone;ZIP code | Post office | Where's our post office? | | 12 |
packages | Parcel lockers and packages | Where big packages go | Post office | Where do big packages get left? | | 12 |
addresses | House numbers and 911 addresses | Who assigns them | County or township | Who assigned my address? | | 12 |
mail_forwarding | Mail forwarding | How to forward | Post office | How do I forward my mail? | | 12 |
# schools | Schools and library | District, bus stops and closings
school_district | School district | Name;Office phone;Website;Registration | School district | What school district are we in? | | 12 |
schools | Assigned schools | Elementary;Middle;High | School district | Which elementary school do we go to? | | 12 |
bus_stops | Bus stops | Where;Route contact | School district | Where's the school bus stop?;Where do kids get the bus? | | 12 |
school_closings | Closings and delays | Where to get alerts | School district | How do I find out about snow days? | | 12 |
private_busing | Private and charter school busing | What the district provides | School district | Does the district bus to private schools? | pa | 12 |
kindergarten | Kindergarten registration | When and how | School district | When do I sign up for kindergarten? | | 12 |
library | Library | Nearest branch;How to get a card | Library | Where's the library? | | 12 |
# safety | Safety and emergencies | Police, fire, ambulance and alerts
emergencies | Emergencies | What to do | Emergency services | What do I do in an emergency? | | 12 | Always call 911 first.
police | Police | Department;Office phone | Police | Who's our police department?;What's the police non-emergency number? | | 12 |
fire | Fire company | Companies;Stations;How to support them | Fire company | Who's our fire company? | | 12 |
ambulance | Ambulance | Provider;Membership | Ambulance service | Should I join the ambulance membership? | pa | 12 | Many Pennsylvania ambulance services sell yearly memberships.
hospitals | Hospitals and urgent care | Nearest hospital;Nearest urgent care | Board's note | Where's the nearest emergency room? | | 12 |
poison_control | Poison control | Number | National | What's the poison control number? | | 12 |
alerts | Emergency alerts | County alerts;Weather alerts | County | How do I get emergency alerts? | | 12 |
gas_wires | Gas leaks and downed wires | Gas emergency;Power emergency | Utilities | A power line is down, who do I call? | | 12 |
animal_control | Animal control and stray dogs | Who to call | State or township | There's a loose dog, who do I call? | | 12 |
wildlife | Wildlife | Who to call | State | There's an injured deer, who do I call? | | 12 |
pests | Spotted lanternfly and pests | How to report;Rules | State | Do I have to report lanternflies? | pa | 12 |
mosquitoes | Mosquitoes | Who sprays;Standing water tips | County | Who sprays for mosquitoes? | | 12 |
flood_zones | Flood zones | Flood map;Homes in a flood zone | Federal | Am I in a flood zone? | | 12 |
radon | Radon | Testing information | State | Should I test for radon? | pa | 12 |
shelters | Shelters and severe weather | Emergency agency;Warming and cooling centers | County | Where do we go if the power is out for days? | | 12 |
neighborhood_watch | Neighborhood watch | Whether there is one;Who runs it | HOA or residents | Is there a neighborhood watch? | | 12 |
# hoa | Common areas and the HOA | What the HOA looks after
hoa_looks_after | What the HOA looks after | List | HOA | Is there a pool or clubhouse?;What do my dues pay for? | | 12 |
stormwater_basins | Stormwater basins | What they do;What not to do;How to report a problem | HOA | Can my kids play in the basin?;Why is there water in the basin? | | 12 |
entrance | Entrance sign and landscaping | Who looks after it;How to report damage | HOA | Who plants the flowers at the entrance? | | 12 |
mowing | Common area mowing | Schedule;Who mows | HOA | When do they mow the common areas? | | 12 |
report_problem | Reporting a common area problem | How to report | HOA | A tree fell on the common land, who do I tell? | | 12 |
events | Community events | Events | HOA | Are there any community events? | | 12 |
groups | Neighborhood groups | Groups;Who runs them | Residents | Is there a neighborhood Facebook group? | | 12 | Say plainly when a group isn't run by the HOA.
managed | How we're managed | Self-managed or company;Since when | HOA | Do we have a management company? | | 12 |
about | About our community | Homes;Builder;Built | HOA | How many homes are here?;Who built our homes? | | 12 |
# pets | Pets and animals | Dog licenses and leash rules
dog_license | Dog licenses | Where to buy;Deadline;Cost | County | Do I need a dog license? | pa | 12 | Pennsylvania dog licenses come from the county treasurer, due January 1.
leash | Leash and pet waste | Township rules | Township | Do dogs have to be on a leash? | | 12 |
barking | Barking dogs | Township rule;Who to call | Township | Who do I call about a barking dog? | | 12 |
chickens | Backyard chickens and farm animals | What zoning allows | Township | Can I keep chickens? | | 12 |
lost_pets | Lost and found pets | Shelter;How to post | County | I found a dog, what do I do? | | 12 |
vets | Vets and pet services | Where to look | Residents | Who's a good vet nearby? | | 12 | The portal's vendor reviews hold residents' ratings.
# home | Home and yard | Water limits, builder warranty and contractors
water_limits | Water restrictions and drought | Where limits are announced | Water authority or state | Can I water my lawn during a drought? | | 12 |
sump_pumps | Sump pumps and downspouts | Where they may drain | Sewer authority | Where can my sump pump drain? | | 12 |
tree_trimming | Trees near power lines | How to ask | Utility | Who trims trees by the power lines? | | 12 |
rain_barrels | Rain barrels and rain gardens | Programs | County | Are there rain barrel programs? | | 12 |
gardening | Gardening help | Extension office | County extension | Who can test my soil? | pa | 12 | Penn State Extension has an office in each county.
generators | Standby generators | Permit;Placement | Township | Do I need a permit for a generator? | | 12 | A generator also needs the HOA's architectural approval.
builder_warranty | Builder warranty | Customer care contact;How to file a claim;Warranty length | Builder | How do I file a warranty claim with the builder? | | 12 |
construction | Construction in the community | Site contact;Work hours;Mud or debris on roads | Builder or township | Who do I call about mud on the road from construction? | | 12 |
contractors | Hiring a contractor | How to check registration | State | How do I check a contractor is registered? | pa | 12 | Pennsylvania registers home improvement contractors with the Attorney General.
# moving_in | Moving in | The new owner checklist
new_owner | New owner checklist | Steps | Mixed | I just moved in, what do I need to do? | | 12 |
welcome | Welcome from the HOA | Welcome note | HOA | Is there a welcome packet? | | 12 |
drivers_license | Driver's license and car registration | License center;Time limit after moving | State | How long do I have to change my driver's license? | pa | 12 | PennDOT gives new residents 60 days.
# moving_out | Selling or moving out | The moving out checklist
moving_out | Moving out checklist | Steps | Mixed | I'm selling my house, what do I need to do? | | 12 | The resale certificate has its own page in the portal.
movers | Movers and moving trucks | Rules for large trucks and pods | Township | Can I park a moving pod in my driveway? | | 12 |
# nearby | Getting around and nearby | Parks, recreation and essentials
parks | Parks and trails | Parks;Trails;Playgrounds | Township | Is there a park nearby? | | 12 |
recreation | Recreation programs | Programs;Public pools | Township or county | Is there a public pool nearby? | | 12 |
transit | Public transit | Routes and stops | Transit agency | Is there a bus nearby? | | 12 |
essentials | Nearby essentials | Grocery;Pharmacy;Gas;Hardware | Board's note | Where's the closest pharmacy? | | 12 |
"""

QA_SECTION = Section("qa", "Board questions and answers", "Answers the board added")


def _slug(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:40]


def _parse() -> tuple[list[Section], list[Topic]]:
    sections, topics, current = [], [], ""
    for raw in _TEXT.strip().splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            key, title, blurb = (p.strip() for p in line[1:].split("|"))
            sections.append(Section(key, title, blurb))
            current = key
            continue
        parts = [p.strip() for p in line.split("|")]
        key, title, fields, runner, asks, pack, months, hint = parts
        labels = [f.strip() for f in fields.split(";") if f.strip()]
        questions = tuple(q.strip() for q in asks.split(";") if q.strip())
        words = frozenset(
            w for w in re.findall(r"[a-z]+", f"{title} {' '.join(questions)}".lower()) if len(w) > 2
        )
        topics.append(
            Topic(
                key=key,
                section=current,
                title=title,
                fields=tuple(Field(_slug(lab), lab) for lab in labels),
                runner=runner,
                asks=questions,
                pack=pack,
                check_months=int(months or 12),
                hint=hint,
                words=words,
            )
        )
    return sections, topics


SECTIONS, TOPICS = _parse()
SECTION_BY_KEY = {s.key: s for s in [*SECTIONS, QA_SECTION]}
BY_KEY = {t.key: t for t in TOPICS}
