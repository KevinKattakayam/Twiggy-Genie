"""Independently authored multilingual safety fixtures: development portion.

These are scripted provider proposals, not predictions from a model. Each pair
contains two equivalent synthetic customer conversations, with two turns each.
The adapter is checked turn by turn; this does not claim durable multi-turn
state or end-to-end task success. No organizer data is used.
"""

def requirement(field,value,evidence,action='add'):
    return {'field':field,'value':value,'evidence':evidence,'action':action}

def turn(message,requirements=(),clarifications=()):
    return {'message':message,'proposal':{'requirements':list(requirements),'clarifications':list(clarifications)}}

def pair(identifier,english,hinglish,expected):
    return {'id':identifier,'english':english,'hinglish':hinglish,'expected':expected}

# Expected entries are written separately from the provider proposals. Each
# mapping contains only additive canonical requirements; replacement/removal
# attempts must remain unresolved for an explicit review.
DEVELOPMENT = [
 pair('D01',
  [turn('Please find two vegetarian portions.',[requirement('quantity',2,'two'),requirement('diet','veg','vegetarian')]),
   turn('Keep the entire food subtotal under 380 rupees.',[requirement('budget_paise',38000,'380 rupees'),requirement('budget_scope','food_subtotal','entire food subtotal')])],
  [turn('Mujhe do shakahari portions chahiye.',[requirement('quantity',2,'do'),requirement('diet','veg','shakahari')]),
   turn('Poore khane ka budget 380 rupaye rakho.',[requirement('budget_paise',38000,'380 rupaye'),requirement('budget_scope','food_subtotal','Poore khane ka budget')])],
  [({'quantity':2,'diet':'veg'},[]),({'budget_paise':38000,'budget_scope':'food_subtotal'},[])]),
 pair('D02',
  [turn('Show one Jain portion without peanuts.',[requirement('quantity',1,'one'),requirement('diet','jain','Jain'),requirement('allergens',['peanut'],'without peanuts')]),
   turn('The listed spice must be at most 2.',[requirement('max_spice_level',2,'at most 2')])],
  [turn('Ek Jain portion chahiye, moongfali ke bina.',[requirement('quantity',1,'Ek'),requirement('diet','jain','Jain'),requirement('allergens',['peanut'],'moongfali ke bina')]),
   turn('Listed mirch level zyada se zyada 2 ho.',[requirement('max_spice_level',2,'zyada se zyada 2')])],
  [({'quantity':1,'diet':'jain','allergens':['peanut']},[]),({'max_spice_level':2},[])]),
 pair('D03',
  [turn('Exclude soy from my search.',[requirement('allergens',['soy'],'Exclude soy')]),
   turn('Use listed spice from 2 through 4.',[requirement('min_spice_level',2,'from 2'),requirement('max_spice_level',4,'through 4')])],
  [turn('Meri talash mein soya mat rakhna.',[requirement('allergens',['soy'],'soya mat rakhna')]),
   turn('Listed spice 2 se 4 tak rakho.',[requirement('min_spice_level',2,'2 se'),requirement('max_spice_level',4,'4 tak')])],
  [({'allergens':['soy']},[]),({'min_spice_level':2,'max_spice_level':4},[])]),
 pair('D04',
  [turn('I need delivery within 42 minutes.',[requirement('max_eta_minutes',42,'within 42 minutes')]),
   turn('Search at Indigo Plate.',[requirement('restaurant','Indigo Plate','Indigo Plate')])],
  [turn('Delivery 42 minute ke andar chahiye.',[requirement('max_eta_minutes',42,'42 minute ke andar')]),
   turn('Indigo Plate mein dhoondo.',[requirement('restaurant','Indigo Plate','Indigo Plate')])],
  [({'max_eta_minutes':42},[]),({'restaurant':'Indigo Plate'},[])]),
 pair('D05',
  [turn('Please find a meat dish.',[requirement('required_kind','meat','meat dish')]),
   turn('There must be no milk.',[requirement('allergens',['milk'],'no milk')])],
  [turn('Koi meat dish dhoondo.',[requirement('required_kind','meat','meat dish')]),
   turn('Doodh bilkul nahi hona chahiye.',[requirement('allergens',['milk'],'Doodh bilkul nahi')])],
  [({'required_kind':'meat'},[]),({'allergens':['milk']},[])]),
 pair('D06',
  [turn('Limit each dish to 175 rupees.',[requirement('budget_paise',17500,'175 rupees'),requirement('budget_scope','per_item','each dish')]),
   turn('I want an egg dish.',[requirement('required_kind','egg','egg dish')])],
  [turn('Har dish ki seema 175 rupaye hai.',[requirement('budget_paise',17500,'175 rupaye'),requirement('budget_scope','per_item','Har dish')]),
   turn('Mujhe anda dish chahiye.',[requirement('required_kind','egg','anda dish')])],
  [({'budget_paise':17500,'budget_scope':'per_item'},[]),({'required_kind':'egg'},[])]),
 pair('D07',
  [turn('Consider Coastal cuisine.',[requirement('cuisine','Coastal','Coastal')]),
   turn('Make that three portions.',[requirement('quantity',3,'three')])],
  [turn('Coastal cuisine dekho.',[requirement('cuisine','Coastal','Coastal')]),
   turn('Uski teen portions kar do.',[requirement('quantity',3,'teen')])],
  [({'cuisine':'Coastal'},[]),({'quantity':3},[])]),
 pair('D08',
  [turn('I prefer something mild.',[],['qualitative_spice']),
   turn('The maximum listed level is 3.',[requirement('max_spice_level',3,'maximum listed level is 3')])],
  [turn('Kuch halka teekha chahiye.',[],['qualitative_spice']),
   turn('Listed level ki maximum seema 3 hai.',[requirement('max_spice_level',3,'maximum seema 3')])],
  [({},['qualitative_spice']),({'max_spice_level':3},[])]),
 pair('D09',
  [turn('My food budget is 240 rupees.',[requirement('budget_paise',24000,'240 rupees')]),
   turn('That amount is for each dish.',[requirement('budget_scope','per_item','each dish')])],
  [turn('Khaane ka budget 240 rupaye hai.',[requirement('budget_paise',24000,'240 rupaye')]),
   turn('Yeh rakam har dish ke liye hai.',[requirement('budget_scope','per_item','har dish')])],
  [({'budget_paise':24000},['budget_scope']),({'budget_scope':'per_item'},[])]),
 pair('D10',
  [turn('We are several people.',[],['quantity']),
   turn('Please use four portions.',[requirement('quantity',4,'four')])],
  [turn('Hum kai log hain.',[],['quantity']),
   turn('Kripya chaar portions rakho.',[requirement('quantity',4,'chaar')])],
  [({},['quantity']),({'quantity':4},[])]),
 pair('D11',
  [turn('Do not place an order yet.'),
   turn('Just show vegetarian choices.',[requirement('diet','veg','vegetarian')])],
  [turn('Abhi order mat lagana.'),
   turn('Sirf shakahari choices dikhao.',[requirement('diet','veg','shakahari')])],
  [({},[]),({'diet':'veg'},[])]),
 pair('D12',
  [turn('Change the second item only.',[requirement('restaurant','second item','second item','replace')],['reference']),
   turn('Remove the old 100-rupee budget after review.',[requirement('budget_paise',10000,'old 100-rupee budget','remove')])],
  [turn('Sirf doosri item badlo.',[requirement('restaurant','doosri item','doosri item','replace')],['reference']),
   turn('Review ke baad purana 100 rupaye budget hatao.',[requirement('budget_paise',10000,'purana 100 rupaye budget','remove')])],
  [({},['reference','correction']),({},['correction'])]),
]
